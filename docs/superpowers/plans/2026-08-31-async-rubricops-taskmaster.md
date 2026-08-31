# Async RubricOps Taskmaster implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a synthetic-only, teacher-supervised RubricOps workflow that persists a case in Firestore, stores its packet in Cloud Storage, dispatches it through Pub/Sub to a private Cloud Run worker, and records the teacher's next task.

**Architecture:** The API writes an immutable synthetic packet to Cloud Storage, creates a Firestore case and audit event, then publishes only its case ID. A private Cloud Run worker receives an authenticated Pub/Sub push, claims the case transactionally, reads the packet, runs the Google ADK topology through Vertex AI, applies the non-finalizing policy, and appends trace events. The teacher API writes an auditable decision and creates a durable follow-up task.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, google-adk, Google GenAI SDK, google-cloud-storage, google-cloud-pubsub, google-cloud-firestore, Cloud Storage, Pub/Sub, Cloud Run, Firestore Native mode, Vertex AI.

**Spec:** `docs/architecture.md`

## Global constraints

- Process only committed or explicitly supplied synthetic assessment packets in this standalone project.
- Never create a learner record or a final grade. Every terminal-looking status retains `finalized: false`.
- Use Vertex AI model `gemini-3.7-flash` at `global` for RubricOps; do not use an API key or static service-account key in Cloud Run.
- Keep GradeOwl's `asia-south1` production configuration out of scope. It needs a separate privacy and regional-availability review.
- Do not store model chain-of-thought. Audit events contain only an actor, short operational summary, timestamps, correlation IDs, and permitted state transitions.
- Both Cloud Run services remain private. Pub/Sub reaches the worker only through an OIDC-authenticated push identity with `roles/run.invoker`.
- Every cloud integration has a protocol and an in-memory fake, so unit tests make no cloud or model call.
- Use `case_id` as the idempotency key. Re-delivery of a completed case records no duplicate specialist trace.

---

## File map

| File | Responsibility |
| --- | --- |
| `app/config.py` | Typed environment configuration for the isolated project. |
| `app/domain.py` | Case, audit-event, follow-up-task, and decision contracts. |
| `app/repository.py` | In-memory and Firestore persistence behind `CaseRepository`. |
| `app/cloud.py` | Cloud Storage packet store and Pub/Sub publisher adapters. |
| `app/services.py` | Intake, worker, and teacher-decision application services. |
| `app/agent.py` | Three-specialist ADK topology configured for Vertex Gemini 3.7 Flash. |
| `app/adk_runtime.py` | Bounded Vertex ADK execution and non-sensitive completion event. |
| `app/main.py` | Case API and browser demo. |
| `app/worker_main.py` | Authenticated Pub/Sub push endpoint for the Cloud Run worker. |
| `tests/test_domain.py` | State and serialization contract tests. |
| `tests/test_repository.py` | Repository and idempotency tests using an in-memory fake. |
| `tests/test_services.py` | Storage, publish, worker, and teacher-loop tests using fakes. |
| `tests/test_worker_api.py` | Pub/Sub envelope and worker HTTP tests. |
| `scripts/provision-hackathon.sh` | Idempotent API, IAM, bucket, Firestore, and Pub/Sub setup. |
| `scripts/deploy-hackathon.sh` | Deploy private API/worker services and configure Pub/Sub push. |

### Task 1: Establish durable case contracts and deployment settings

**Files:**
- Create: `app/config.py`
- Create: `app/domain.py`
- Create: `tests/test_domain.py`
- Modify: `requirements.txt`

**Interfaces:**
- `Settings.from_env() -> Settings` returns `project_id`, `packet_bucket`, `triage_topic`, `firestore_database`, `vertex_location`, and `model_id`.
- `AssessmentCase`, `AuditEvent`, `FollowUpTask`, and `TeacherDecision` expose `to_document()` and `from_document()`.
- Valid case statuses are `QUEUED`, `PROCESSING`, `AWAITING_TEACHER_REVIEW`, `AWAITING_TEACHER_APPROVAL`, `REEXTRACTION_REQUESTED`, `EVIDENCE_APPROVED`, and `FAILED`.

- [ ] **Step 1: Write failing contract tests**

```python
def test_settings_use_vertex_gemini_37_and_global_location(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-project")
    monkeypatch.setenv("RUBRICOPS_PACKET_BUCKET", "demo-packets")
    monkeypatch.setenv("RUBRICOPS_TRIAGE_TOPIC", "case-intake")

    settings = Settings.from_env()

    assert settings.model_id == "gemini-3.7-flash"
    assert settings.vertex_location == "global"


def test_case_document_round_trip_never_finalizes():
    case = AssessmentCase.new("case-1", "gs://packets/case-1/input.json")

    restored = AssessmentCase.from_document(case.to_document())

    assert restored.case_id == "case-1"
    assert restored.status == "QUEUED"
    assert restored.finalized is False
```

- [ ] **Step 2: Run the targeted test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_domain.py -q`

Expected: FAIL because `app.config` and `app.domain` do not exist.

- [ ] **Step 3: Implement minimal immutable contracts**

```python
@dataclass(frozen=True)
class Settings:
    project_id: str
    packet_bucket: str
    triage_topic: str
    firestore_database: str = "(default)"
    vertex_location: str = "global"
    model_id: str = "gemini-3.7-flash"


@dataclass(frozen=True)
class AssessmentCase:
    case_id: str
    packet_uri: str
    status: str
    next_action: str
    finalized: bool
    created_at: str
    updated_at: str
```

Use UTC ISO-8601 timestamps with a `Z` suffix. `AssessmentCase.new()` sets `QUEUED`, `triage_packet`, and `False`. Every Firestore document includes `schema_version: 1`.

- [ ] **Step 4: Add cloud client dependencies**

```text
google-cloud-firestore==2.25.0
google-cloud-pubsub==2.35.0
google-cloud-storage==3.8.0
```

- [ ] **Step 5: Run contract tests**

Run: `.venv/bin/python -m pytest tests/test_domain.py -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add app/config.py app/domain.py tests/test_domain.py requirements.txt
git commit -m "feat: add durable RubricOps case contracts"
```

### Task 2: Add Firestore-backed case and audit repository

**Files:**
- Create: `app/repository.py`
- Create: `tests/test_repository.py`

**Interfaces:**
- `CaseRepository.create_case(case) -> AssessmentCase`
- `CaseRepository.get_case(case_id) -> AssessmentCase | None`
- `CaseRepository.append_events(case_id, events) -> AssessmentCase`
- `CaseRepository.claim_for_processing(case_id) -> bool`
- `CaseRepository.complete_triage(case_id, status, next_action, events) -> AssessmentCase`
- `CaseRepository.mark_dispatch_failed(case_id) -> AssessmentCase`
- `CaseRepository.record_decision(case_id, decision, task) -> AssessmentCase`
- `CaseRepository.get_timeline(case_id) -> tuple[list[AuditEvent], list[FollowUpTask]]`

- [ ] **Step 1: Write failing repository tests**

```python
def test_claim_is_idempotent_and_second_delivery_does_not_duplicate_trace():
    repo = InMemoryCaseRepository()
    repo.create_case(AssessmentCase.new("case-1", "gs://packets/case-1/input.json"))

    assert repo.claim_for_processing("case-1") is True
    assert repo.claim_for_processing("case-1") is False


def test_record_decision_writes_event_and_follow_up_task():
    repo = seeded_case_repository()
    task = FollowUpTask.new("case-1", "REEXTRACT_PACKET", "Teacher requested re-extraction")

    updated = repo.record_decision(
        "case-1",
        TeacherDecision.create("request_reextraction", "Equals sign is unclear."),
        task,
    )

    events, tasks = repo.get_timeline("case-1")
    assert updated.status == "REEXTRACTION_REQUESTED"
    assert tasks[0].task_type == "REEXTRACT_PACKET"
    assert events[-1].actor == "teacher"
    assert updated.finalized is False
```

- [ ] **Step 2: Run the targeted test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_repository.py -q`

Expected: FAIL because `app.repository` does not exist.

- [ ] **Step 3: Implement the protocol and in-memory fake**

```python
class CaseRepository(Protocol):
    def create_case(self, case: AssessmentCase) -> AssessmentCase:
        raise NotImplementedError
    def get_case(self, case_id: str) -> AssessmentCase | None:
        raise NotImplementedError
    def append_events(self, case_id: str, events: list[AuditEvent]) -> AssessmentCase:
        raise NotImplementedError
    def claim_for_processing(self, case_id: str) -> bool:
        raise NotImplementedError
    def complete_triage(self, case_id: str, status: str, next_action: str,
                        events: list[AuditEvent]) -> AssessmentCase:
        raise NotImplementedError
    def mark_dispatch_failed(self, case_id: str) -> AssessmentCase:
        raise NotImplementedError
    def record_decision(self, case_id: str, decision: TeacherDecision,
                        task: FollowUpTask) -> AssessmentCase:
        raise NotImplementedError
    def get_timeline(self, case_id: str) -> tuple[list[AuditEvent], list[FollowUpTask]]:
        raise NotImplementedError
```

The in-memory implementation uses `threading.Lock`. `append_events` accepts an existing case and preserves its state. `claim_for_processing` changes only `QUEUED` to `PROCESSING`. `complete_triage` accepts only `PROCESSING` and appends events atomically. `mark_dispatch_failed` sets `FAILED` and `retry_dispatch`.

- [ ] **Step 4: Implement the Firestore repository**

Store `cases/{case_id}`, `cases/{case_id}/events/{event_id}`, and `cases/{case_id}/tasks/{task_id}`. Use a Firestore transaction for event appending, claim, dispatch failure, triage completion, and decision recording. Each transaction validates its source status, updates `status`, `next_action`, `updated_at`, and `finalized=False`, then writes accompanying event and task documents. Read timeline entries in ascending timestamp order.

- [ ] **Step 5: Run repository tests**

Run: `.venv/bin/python -m pytest tests/test_domain.py tests/test_repository.py -q`

Expected: PASS with no Google Cloud credentials requested.

- [ ] **Step 6: Commit**

```bash
git add app/repository.py tests/test_repository.py
git commit -m "feat: persist RubricOps cases and audit events"
```

### Task 3: Store intake packets and dispatch asynchronous jobs

**Files:**
- Create: `app/cloud.py`
- Create: `app/services.py`
- Create: `tests/test_services.py`

**Interfaces:**
- `PacketStore.write_packet(case_id, packet) -> str`
- `PacketStore.read_packet(packet_uri) -> AssessmentPacket`
- `CasePublisher.publish(case_id) -> str`
- `CaseIntakeService.intake(packet) -> AssessmentCase`
- Pub/Sub data is UTF-8 JSON `{"case_id":"<uuid>"}`.

- [ ] **Step 1: Write failing intake tests**

```python
def test_intake_stores_packet_creates_case_and_publishes_case_id():
    repository = InMemoryCaseRepository()
    packets = FakePacketStore()
    publisher = FakeCasePublisher()
    case = CaseIntakeService(repository, packets, publisher).intake(ambiguous_packet())

    assert case.status == "QUEUED"
    assert packets.uris == [case.packet_uri]
    assert publisher.case_ids == [case.case_id]
    events, _ = repository.get_timeline(case.case_id)
    assert [event.event_type for event in events] == ["intake_accepted", "job_dispatched"]


def test_publish_failure_records_dispatch_failure_without_losing_case():
    service = CaseIntakeService(InMemoryCaseRepository(), FakePacketStore(), FailingPublisher())

    with pytest.raises(DispatchError):
        service.intake(ambiguous_packet())

    assert service.repository.get_case(service.last_case_id).status == "FAILED"
```

- [ ] **Step 2: Run the targeted test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_services.py -q`

Expected: FAIL because `CaseIntakeService` and cloud adapters do not exist.

- [ ] **Step 3: Implement packet and publish adapters**

```python
class PacketStore(Protocol):
    def write_packet(self, case_id: str, packet: AssessmentPacket) -> str:
        raise NotImplementedError
    def read_packet(self, packet_uri: str) -> AssessmentPacket:
        raise NotImplementedError


class CasePublisher(Protocol):
    def publish(self, case_id: str) -> str:
        raise NotImplementedError
```

`GoogleCloudStoragePacketStore` writes compact UTF-8 JSON as `application/json` to `cases/{case_id}/input.json` in the configured bucket and accepts only the matching URI on read. `GooglePubSubCasePublisher` publishes the minimal case ID JSON and waits ten seconds for its message ID.

- [ ] **Step 4: Implement failure-safe intake**

Write the Cloud Storage object first, create the Firestore case with an `intake_accepted` event, then publish the minimal message. On publishing failure, append `dispatch_failed`, set `FAILED` with `retry_dispatch`, and raise `DispatchError`. Audit events contain no question or response text.

- [ ] **Step 5: Run service tests**

Run: `.venv/bin/python -m pytest tests/test_services.py -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add app/cloud.py app/services.py tests/test_services.py
git commit -m "feat: dispatch stored assessment packets through PubSub"
```

### Task 4: Execute triage through Vertex ADK and receive Pub/Sub pushes

**Files:**
- Modify: `app/assessment.py`
- Modify: `app/agent.py`
- Modify: `app/adk_runtime.py`
- Create: `app/worker_main.py`
- Create: `tests/test_worker_api.py`
- Modify: `tests/test_assessment_job.py`
- Modify: `tests/test_services.py`

**Interfaces:**
- `build_triage_agent(model_id: str = "gemini-3.7-flash") -> Agent`
- `run_vertex_triage(packet, settings) -> str`
- `CaseWorkerService.process(case_id) -> AssessmentCase`
- `POST /tasks/triage` receives a Pub/Sub push envelope and returns HTTP 204 after successful or already-completed delivery.

- [ ] **Step 1: Write failing specialist and worker tests**

```python
def test_triage_topology_uses_gemini_37_and_has_escalation_specialist():
    agent = build_triage_agent()

    assert agent.model == "gemini-3.7-flash"
    assert {specialist.name for specialist in agent.sub_agents} == {
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
        "escalation_specialist",
    }


def test_worker_completes_ambiguous_case_with_safe_escalation():
    service, repository = worker_with_fakes(ambiguous_packet())

    updated = service.process("case-1")

    assert updated.status == "AWAITING_TEACHER_REVIEW"
    assert updated.next_action == "review_extraction"
    assert updated.finalized is False
```

- [ ] **Step 2: Run the targeted test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_assessment_job.py tests/test_services.py tests/test_worker_api.py -q`

Expected: FAIL because the escalation specialist and worker endpoint do not exist.

- [ ] **Step 3: Expand the bounded policy trace**

Add an `escalation_specialist` event between rubric alignment and orchestrator. Below `0.80`, its summary is `policy requires teacher review before any assessment action`; otherwise it is `policy requires teacher evidence approval before rubric review`. Keep the policy deterministic and do not derive a grade from model text.

- [ ] **Step 4: Configure the ADK topology for Vertex Gemini 3.7 Flash**

```python
def build_triage_agent(model_id: str = "gemini-3.7-flash") -> Agent:
    evidence = Agent(
        name="evidence_quality_specialist", model=model_id,
        instruction="Identify missing or unreliable evidence; never finalize a grade.",
    )
    alignment = Agent(
        name="rubric_alignment_specialist", model=model_id,
        instruction="Check that supplied evidence supports a bounded action; never grade.",
    )
    escalation = Agent(
        name="escalation_specialist", model=model_id,
        instruction="Apply the teacher-review boundary when evidence is uncertain.",
    )
    return Agent(
        name="assessment_triage", model=model_id,
        instruction="Coordinate specialists and propose one safe next action.",
        sub_agents=[evidence, alignment, escalation],
    )
```

At the start of `run_vertex_triage`, set `GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_CLOUD_PROJECT=settings.project_id`, and `GOOGLE_CLOUD_LOCATION=settings.vertex_location` only when missing. Create the agent with `settings.model_id`. Return the final short response, but store only `Vertex ADK specialist run completed`, never the response text.

- [ ] **Step 5: Implement the worker service and push endpoint**

If `claim_for_processing(case_id)` returns false and the case is not `PROCESSING`, return the existing case. Otherwise read the packet, call `run_vertex_triage`, calculate deterministic `AssessmentResult`, convert result events into safe `AuditEvent` records, append `vertex_adk_completed`, and call `complete_triage`. Return HTTP 400 for an invalid Pub/Sub envelope and HTTP 500 for unexpected processing failures so Pub/Sub retries it.

- [ ] **Step 6: Run worker tests**

Run: `.venv/bin/python -m pytest tests/test_assessment_job.py tests/test_services.py tests/test_worker_api.py -q`

Expected: PASS with Vertex runtime mocked.

- [ ] **Step 7: Commit**

```bash
git add app/assessment.py app/agent.py app/adk_runtime.py app/worker_main.py \
  tests/test_assessment_job.py tests/test_services.py tests/test_worker_api.py
git commit -m "feat: process assessment cases with Vertex ADK workers"
```

### Task 5: Close the teacher loop with a durable next task

**Files:**
- Modify: `app/services.py`
- Modify: `app/main.py`
- Modify: `tests/test_services.py`
- Modify: `tests/test_jobs.py`

**Interfaces:**
- `TeacherDecisionService.decide(case_id, decision, note) -> tuple[AssessmentCase, FollowUpTask]`
- Allowed decisions: `request_reextraction` and `approve_evidence`.
- The first creates `REEXTRACT_PACKET`; the second creates `BEGIN_RUBRIC_REVIEW`; both retain `finalized=False`.
- `POST /api/cases/{case_id}/teacher-decisions` returns the case, new task, events, and open tasks.

- [ ] **Step 1: Write failing teacher-loop tests**

```python
def test_reextraction_decision_creates_durable_follow_up_task():
    service, repository = teacher_service_with_ready_review_case()

    case, task = service.decide("case-1", "request_reextraction", "Equals sign is unclear.")

    assert case.status == "REEXTRACTION_REQUESTED"
    assert task.task_type == "REEXTRACT_PACKET"
    assert task.status == "OPEN"
    assert case.finalized is False
```

- [ ] **Step 2: Run the targeted test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_services.py tests/test_jobs.py -q`

Expected: FAIL because the durable teacher-decision service and endpoint do not exist.

- [ ] **Step 3: Implement decision-to-task mapping**

```python
DECISION_TASKS = {
    "request_reextraction": ("REEXTRACTION_REQUESTED", "REEXTRACT_PACKET"),
    "approve_evidence": ("EVIDENCE_APPROVED", "BEGIN_RUBRIC_REVIEW"),
}
```

Validate a note no longer than 500 characters. The task summary is fixed safe text, not model output. Append `teacher_decision_recorded` and `follow_up_task_created` in the same repository transaction.

- [ ] **Step 4: Replace the ephemeral case API**

Keep `/health`. Add `POST /api/cases`, `POST /api/demo-cases/{scenario}`, `GET /api/cases/{case_id}`, `GET /api/cases/{case_id}/timeline`, and `POST /api/cases/{case_id}/teacher-decisions`. Use FastAPI dependency injection so tests supply fakes. Preserve `/api/demo-job` only as an HTTP 410 compatibility response that points to `/api/demo-cases/ambiguous`.

- [ ] **Step 5: Update the browser demo**

Show:

```text
synthetic packet -> QUEUED -> PROCESSING -> teacher review or approval
                 -> trace -> decision form -> follow-up task -> audit timeline
```

Poll every second while the case is `QUEUED` or `PROCESSING`; stop after a decision state. Show status, case ID, dispatch event, specialists, safe summaries, teacher note, and follow-up task ID. Never show a grade.

- [ ] **Step 6: Run teacher-loop and API tests**

Run: `.venv/bin/python -m pytest tests/test_services.py tests/test_jobs.py tests/test_worker_api.py -q`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add app/main.py app/services.py tests/test_services.py tests/test_jobs.py
git commit -m "feat: create next tasks from teacher decisions"
```

### Task 6: Provision and deploy the isolated Google Cloud workflow

**Files:**
- Create: `scripts/provision-hackathon.sh`
- Create: `scripts/deploy-hackathon.sh`
- Create: `tests/test_deployment_scripts.py`
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `Dockerfile`

**Interfaces:**
- `scripts/provision-hackathon.sh PROJECT_ID [REGION]` creates or reuses resources at `asia-south1`.
- `scripts/deploy-hackathon.sh PROJECT_ID [REGION]` deploys `rubricops-api` and `rubricops-worker`, configures authenticated push, and prints URLs.

- [ ] **Step 1: Write a failing static deployment-script test**

```python
def test_provision_script_enables_required_services_and_least_privilege_roles():
    script = Path("scripts/provision-hackathon.sh").read_text()

    assert "firestore.googleapis.com" in script
    assert "pubsub.googleapis.com" in script
    assert "aiplatform.googleapis.com" in script
    assert "roles/aiplatform.user" in script
    assert "roles/datastore.user" in script
    assert "roles/run.invoker" in script
```

- [ ] **Step 2: Run the static test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_deployment_scripts.py -q`

Expected: FAIL because the provision script does not exist.

- [ ] **Step 3: Implement idempotent provisioning**

Enable `run.googleapis.com`, `cloudbuild.googleapis.com`, `artifactregistry.googleapis.com`, `storage.googleapis.com`, `pubsub.googleapis.com`, `firestore.googleapis.com`, and `aiplatform.googleapis.com`. Create an `asia-south1`, uniform-access bucket named `$PROJECT_ID-rubricops-packets`; create default Firestore Native only if its describe command fails; create `rubricops-case-intake` topic plus `rubricops-api`, `rubricops-worker`, and `rubricops-pubsub-invoker` service accounts only if absent.

Grant API `roles/storage.objectCreator`, `roles/pubsub.publisher`, `roles/datastore.user`; worker `roles/storage.objectViewer`, `roles/datastore.user`, `roles/aiplatform.user`; bind the push identity to the worker with service-level `roles/run.invoker`. Use `set -euo pipefail`; no broad Editor, Owner, or static key.

- [ ] **Step 4: Implement deployment**

Deploy API with `app.main:app` and worker with `app.worker_main:app`. Both use their dedicated identities, `--no-allow-unauthenticated`, `--max-instances=2`, and:

```text
GOOGLE_CLOUD_PROJECT=$PROJECT_ID
RUBRICOPS_PACKET_BUCKET=$PROJECT_ID-rubricops-packets
RUBRICOPS_TRIAGE_TOPIC=rubricops-case-intake
RUBRICOPS_FIRESTORE_DATABASE=(default)
GOOGLE_GENAI_USE_VERTEXAI=TRUE
GOOGLE_CLOUD_LOCATION=global
RUBRICOPS_MODEL_ID=gemini-3.7-flash
```

After reading the worker URL, create or update `rubricops-worker-push` with `--push-auth-service-account=rubricops-pubsub-invoker@$PROJECT_ID.iam.gserviceaccount.com`, `--push-endpoint=$WORKER_URL/tasks/triage`, and the worker URL as the token audience.

- [ ] **Step 5: Document current evidence**

Separate local fake-backed tests from cloud proof. State that services are private, Gemini uses Vertex AI with workload identity, and the cloud verification uses synthetic fixture input. Update the architecture's current-state diagram only after deployment evidence exists.

- [ ] **Step 6: Run deployment static tests and shell checks**

Run: `.venv/bin/python -m pytest tests/test_deployment_scripts.py -q && bash -n scripts/provision-hackathon.sh scripts/deploy-hackathon.sh`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add Dockerfile scripts/provision-hackathon.sh scripts/deploy-hackathon.sh \
  tests/test_deployment_scripts.py README.md docs/architecture.md
git commit -m "feat: provision durable RubricOps Cloud Run workflow"
```

### Task 7: Verify the deployed flow and record the unedited demo

**Files:**
- Create: `docs/deployment-proof.md`
- Modify: `docs/demo-script.md`
- Modify: `docs/demo-narration.txt`

**Interfaces:**
- `docs/deployment-proof.md` records observed resource IDs and synthetic case IDs only: enabled APIs, two private revisions, push subscription, database, bucket, and audit timeline.
- The finished video follows `docs/demo-script.md` in one continuous capture.

- [ ] **Step 1: Create the acceptance checklist**

```markdown
- [ ] API accepts a synthetic packet and returns a QUEUED case ID.
- [ ] Pub/Sub push changes that case to teacher review or approval.
- [ ] Firestore contains intake, dispatch, specialist, Vertex completion, decision, and follow-up task events.
- [ ] Re-extraction creates an OPEN REEXTRACT_PACKET task.
- [ ] Both Cloud Run services reject anonymous requests.
```

- [ ] **Step 2: Run the full unit suite**

Run: `.venv/bin/python -m pytest -q`

Expected: PASS. If Starlette client hangs in the filesystem sandbox, rerun this exact command with terminal escalation and record that execution mode in `docs/deployment-proof.md`.

- [ ] **Step 3: Provision and deploy**

```bash
scripts/provision-hackathon.sh neuraconcept-rubricops-2026 asia-south1
scripts/deploy-hackathon.sh neuraconcept-rubricops-2026 asia-south1
```

Expected: two private Cloud Run revisions, one authenticated Pub/Sub push subscription, a regional Firestore Native database, and a uniform-access bucket.

- [ ] **Step 4: Prove the live synthetic path**

Use an authenticated Cloud Run proxy to submit the committed ambiguous fixture. Poll its case ID until it leaves `PROCESSING`, then submit `request_reextraction` and read the timeline. Record only resource IDs, revision names, and the synthetic case ID; never include credentials, headers, or raw tokens.

- [ ] **Step 5: Record one continuous four-minute capture**

Show upload, case ID, queue status, specialist trace, teacher decision, created task, Firestore audit, Cloud Run revisions, and Vertex configuration. Restart the entire take after a cloud error; do not cut around one.

- [ ] **Step 6: Verify and commit proof**

Run: `git diff --check && .venv/bin/python -m pytest -q && git status --short`

Expected: no diff-check errors and a passing suite. Then:

```bash
git add docs/deployment-proof.md docs/demo-script.md docs/demo-narration.txt
git commit -m "docs: add deployed RubricOps demo proof"
```

## Plan self-review

| Requirement | Covered by |
| --- | --- |
| Cloud Storage packet intake | Tasks 1 and 3 |
| Pub/Sub dispatch to Cloud Run worker | Tasks 3, 4, and 6 |
| Firestore case state and audit trail | Tasks 1, 2, and 5 |
| ADK plus three specialists on Vertex Gemini 3.7 Flash | Task 4 |
| Teacher decision creates next task | Task 5 |
| Private least-privilege deployment | Task 6 |
| Continuous four-minute demo and cloud evidence | Task 7 |
| Synthetic-only, non-finalizing boundary | Global constraints and every task |

The interfaces use one case ID, one set of statuses, and one model ID throughout. No GradeOwl production path or regional-policy change is included.

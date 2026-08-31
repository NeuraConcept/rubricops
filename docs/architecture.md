# RubricOps architecture

**Status:** Implemented synthetic workflow; private-cloud deployment pending live evidence
**Data classification:** Synthetic data only in the current workflow
**Primary decision:** RubricOps may recommend and route an assessment action; it
must never finalize a grade or alter a learner record.

## 1. Purpose

RubricOps is a teacher-supervised assessment-exception workflow. It handles
the part of assessment operations that is unsafe to hide behind a single model
score: incomplete extraction, missing rubric evidence, conflicting packet
contents, and the resulting teacher decision.

It is deliberately not a general-purpose grading engine. GradeOwl owns
grading, exams, organizations, teacher authorization, student records, and
the core assessment lifecycle. RubricOps is the control plane that turns
uncertain evidence into a traceable, bounded next action.

### Product outcome

For every assessment packet, a teacher can answer four questions quickly:

1. What evidence was supplied?
2. Is it safe to act on automatically?
3. If not, what exact action is needed next?
4. Who made the final decision and why?

The core safety invariant is:

> No model output can directly finalize a grade, overwrite a learner record,
> or bypass a teacher's approval.

## 2. Scope and terminology

| Term | Meaning |
| --- | --- |
| Assessment packet | Question, expected answer, student response, and extraction-confidence signal. |
| Specialist | A narrowly instructed evaluator for one evidence concern. |
| Orchestrator | The Google ADK parent that synthesizes specialist work into a next action. |
| Review case | A durable production record for a packet that requires a teacher decision. |
| Teacher decision | A human-approved action such as approving evidence or requesting re-extraction. It is not an automated grade. |
| Audit event | An append-only actor, reason, timestamp, and correlation record for a case. |

The current prototype supports only synthetic packets. It should not be
connected to student files, live GradeOwl databases, or school workflows until
the target controls in this document are implemented and approved.

## 3. Architecture at a glance

### 3.1 Implemented RubricOps workflow

```mermaid
flowchart LR
    U[Teacher / judge] --> API[Private Cloud Run intake API]
    API --> CS[Cloud Storage packet]
    API --> FS[(Firestore PUBLISH_PENDING case + audit)]
    API --> PS[Pub/Sub case ID]
    PS -->|OIDC push| W[Private Cloud Run worker]
    W --> CS
    W --> ADK[Google ADK orchestration]
    ADK --> G[Vertex AI Gemini 3.7 Flash]
    W --> FS
    U -->|teacher decision| API
    API --> T[Durable follow-up task]
    T --> FS
```

The checked-in implementation uses local in-memory adapters for the
credential-free synthetic path and Cloud Storage, Firestore, Pub/Sub, and
Vertex adapters for the private Cloud Run path. The deployment scripts exist,
but this document does not claim a live upgraded case until deployment proof
is recorded.

### 3.2 Target GradeOwl integration

```mermaid
flowchart TB
    GW[GradeOwl Web / Flutter] --> GO[GradeOwl backend]
    GO --> AUTH[Existing organization and teaching-assignment authorization]
    GO --> FILES[Private assessment object storage]
    GO --> CASES[(Review-case and audit tables)]
    GO --> EVENTS[Asynchronous job trigger]

    EVENTS --> RO[RubricOps orchestration service]
    RO --> AI[Existing AI service]
    AI --> VERTEX[Vertex AI Gemini]
    RO --> CASES
    RO --> ACTIVITY[Existing GradeOwl activity log]

    GW --> REVIEW[Teacher review queue]
    REVIEW --> GO
    GO --> CASES
```

The target is intentionally an integration, not a second school platform.
RubricOps should reuse GradeOwl's authenticated API, organization boundaries,
exam authorization, private file access, activity logging, and production
Vertex identity path.

## 4. Current implementation

### 4.1 Components

| Component | Location | Responsibility | Boundary |
| --- | --- | --- | --- |
| Intake API | `app/main.py` | Selects a committed synthetic fixture, verifies the caller, creates a case assigned to that principal, and publishes its case ID. | Cloud runtime is private; local demo uses in-memory adapters. |
| Packet and queue adapters | `app/cloud.py` | Writes immutable packet JSON and publishes only `{"case_id": "..."}`. | No raw packet text enters Pub/Sub. |
| Case repository | `app/repository.py` | Maintains Firestore `cases`, `events`, and `tasks` records through state-checked transitions. | The local adapter is only for reproducible tests and demo. |
| Deterministic policy | `app/assessment.py` | Produces a reproducible specialist trace and bounded next action. | It routes evidence; it never derives a grade. |
| ADK topology | `app/agent.py` | Defines the triage parent and three bounded specialists. | No model response is retained in the audit log. |
| Vertex runtime | `app/adk_runtime.py` | Uses application-default credentials and Vertex Gemini 3.7 Flash for a synthetic triage call. | A failed call releases its case for Pub/Sub redelivery. |
| Worker endpoint | `app/worker_main.py` | Receives authenticated Pub/Sub push, claims an idempotent case, and stores the safe trace. | Cloud Run IAM is the external authorization boundary. |
| Teacher decision service | `app/services.py` | Turns an assigned teacher's decision into a state transition and an open next task. | Only two explicit decisions are accepted. |
| Teacher authentication | `app/auth.py` | Verifies a Google OIDC token for the Cloud Run API audience and exposes a stable principal subject. | Local demo uses the fixed synthetic teacher identity. |
| Container | `Dockerfile` | Packages the API and worker entry points for Cloud Run source builds. | Cloud configuration is supplied at deployment, never embedded. |

### 4.2 Specialist topology

`assessment_triage` is the parent ADK orchestrator. It contains three bounded
specialists, all configured for Vertex Gemini 3.7 Flash:

| Agent | Input | Output responsibility | Prohibited action |
| --- | --- | --- | --- |
| `evidence_quality_specialist` | Extraction-confidence and supplied packet evidence | State whether evidence is sufficient to act on. | Finalizing a grade or changing a learner record. |
| `rubric_alignment_specialist` | Question, expected answer, and response | Flag absent or conflicting rubric evidence. | Finalizing a grade or changing a learner record. |
| `escalation_specialist` | Specialist findings and confidence policy | Route uncertainty to teacher review or teacher approval. | Finalizing a grade or changing a learner record. |
| `assessment_triage` | The packet and specialist context | Recommend one bounded next action with a reason. | Inventing absent facts, finalizing a grade, or changing a learner record. |

The deterministic path mirrors this topology in its event sequence:

```text
intake
  -> evidence_quality_specialist
  -> rubric_alignment_specialist
  -> escalation_specialist
  -> orchestrator
  -> teacher
```

This makes the local fixture reproducible. The worker executes the same ADK
topology through Vertex AI, then persists only a bounded completion summary,
not model reasoning or model response text.

### 4.3 Current request flow

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI API
    participant S as Cloud Storage
    participant F as Firestore
    participant P as Pub/Sub
    participant W as Cloud Run worker
    participant V as Vertex ADK

    B->>A: POST /api/cases synthetic packet
    A->>S: write cases/{case_id}/input.json
    A->>F: create PUBLISH_PENDING case + intake event
    A->>P: publish {case_id}
    A->>F: confirm QUEUED case + dispatch event
    P->>W: OIDC-authenticated push
    W->>F: transactionally claim PROCESSING
    W->>S: read packet
    W->>V: run bounded specialist topology
    W->>F: write specialist trace + teacher state
    B->>A: POST teacher decision
    A->>F: write decision, follow-up task, and audit events
    A-->>B: updated case; finalized=false
```

The two built-in scenarios are:

| Scenario | Confidence | Result | Next action |
| --- | ---: | --- | --- |
| `ambiguous` | 0.47 | `AWAITING_TEACHER_REVIEW` | `review_extraction` |
| `clear` | 0.98 | `AWAITING_TEACHER_APPROVAL` | `approve_or_correct` |

Both remain `finalized=false`.

### 4.4 API contract

| Endpoint | Purpose | Key response fields | Failure behavior |
| --- | --- | --- | --- |
| `GET /health` | Process health probe. | `status` | Intended for runtime health checks. |
| `POST /api/cases` | Creates a durable case from a committed synthetic fixture ID. | `case_id`, `status`, `packet_uri`, `events` | `401` for an invalid OIDC identity; `503` returns the pending `case_id` if dispatch is unconfirmed. |
| `POST /api/cases/{case_id}/dispatch` | Retries a durable `PUBLISH_PENDING` outbox case. | Updated case and dispatch event. | `404` for an unknown case; safe no-op after it has moved beyond dispatch. |
| `POST /api/demo-cases/{scenario}` | Runs the committed local synthetic fixture through the same case contract. | Full non-finalizing case trace. | `422` for a scenario other than `ambiguous` or `clear`. |
| `GET /api/cases/{case_id}` | Retrieves a durable case. | Case, safe events, and open tasks. | `404` for an unknown case. |
| `GET /api/cases/{case_id}/timeline` | Retrieves a case and its complete safe audit timeline. | Case, events, and open tasks. | `404` for an unknown case. |
| `POST /api/cases/{case_id}/teacher-decisions` | Records an allowed teacher decision and creates a next task. | Updated case plus `follow_up_task`. | `409` for an invalid state; `422` for invalid input. |
| `POST /api/demo-job` | Legacy compatibility route. | None. | Always `410`; callers must use durable demo cases. |

The teacher-decision request permits only `approve_evidence` and
`request_reextraction`. It transactionally writes a decision event and a
follow-up task, moves the case to `EVIDENCE_APPROVED` or
`REEXTRACTION_REQUESTED`, and retains `finalized=false`.

## 5. Data model and state

### 5.1 Implemented structures

```text
AssessmentPacket
  question: str
  expected_answer: str
  student_answer: str
  extraction_confidence: float

AssessmentCase
  case_id: UUID string
  packet_uri: gs://bucket/cases/{case_id}/input.json
  status: str
  next_action: str
  finalized: bool
  authorized_teacher_subject: immutable Google OIDC subject
  lease_expires_at: optional processing lease timestamp
  processing_attempt_id: opaque token required for worker-owned writes
  created_at, updated_at

AuditEvent
  event_id: UUID string
  case_id: UUID string
  event_type: allowlisted string
  actor: str
  summary: redacted operational string
  occurred_at: timestamp

FollowUpTask
  task_id: UUID string
  case_id: UUID string
  task_type: REEXTRACT_PACKET | BEGIN_RUBRIC_REVIEW
  summary: fixed safe string
  status: OPEN
  created_at: timestamp

TeacherDecision
  decision: request_reextraction | approve_evidence
  note: bounded teacher text (maximum 500 characters)
  teacher_subject: immutable authenticated principal
  decided_at: timestamp
```

The `CaseRepository` protocol has a thread-safe `InMemoryCaseRepository` for
reproducible tests and a `FirestoreCaseRepository` for deployment. Firestore
stores `cases/{case_id}` with `events/{event_id}` and `tasks/{task_id}`
subcollections. State transitions and their accompanying events use a single
transaction. Packet content lives in the Cloud Storage object, never in the
Pub/Sub message or audit event.

### 5.2 State model

```mermaid
stateDiagram-v2
    [*] --> PUBLISH_PENDING: stored packet and intake event
    PUBLISH_PENDING --> QUEUED: confirmed Pub/Sub publish
    PUBLISH_PENDING --> PUBLISH_PENDING: unconfirmed publish; retry dispatch
    QUEUED --> PROCESSING: worker transaction claim creates a unique attempt token
    PROCESSING --> QUEUED: transient read or Vertex failure
    PROCESSING --> PROCESSING: active lease returns a retryable response
    PROCESSING --> PROCESSING: expired lease is reclaimed by redelivery
    PROCESSING --> AWAITING_TEACHER_REVIEW: confidence < 0.80
    PROCESSING --> AWAITING_TEACHER_APPROVAL: confidence >= 0.80
    AWAITING_TEACHER_REVIEW --> REEXTRACTION_REQUESTED: teacher requests re-extraction
    AWAITING_TEACHER_APPROVAL --> EVIDENCE_APPROVED: teacher approves evidence
    REEXTRACTION_REQUESTED --> [*]
    EVIDENCE_APPROVED --> [*]

    note right of AWAITING_TEACHER_REVIEW
      No automated finalization
    end note
```

No state in the prototype transitions to `graded`, `complete`, or a student
record mutation.

### 5.3 Target durable review-case model

For GradeOwl, a review case should be persisted against its existing exam and
organization boundaries. A minimum durable record is:

```text
ReviewCase
  id
  organization_id
  exam_id
  question_id
  submission_id
  source_file_reference
  reason_code
  confidence_snapshot
  status
  next_action
  assigned_teacher_id
  created_at, updated_at, resolved_at

ReviewCaseEvent
  id
  review_case_id
  actor_type                 # system, specialist, teacher, administrator
  actor_id                   # nullable only for a system event
  action                     # allowlisted
  redacted_reason
  correlation_id
  created_at
```

The durable model must store object references and redacted operational
reasons, not unrestricted model prompts, raw images, student responses, or
chain-of-thought-like internal reasoning.

## 6. Security and privacy

### 6.1 Current safety controls

The prototype has the following intentional controls:

- Synthetic input only.
- No code path finalizes a grade or modifies a learner record.
- Cloud Run receives Vertex configuration and application-default credentials;
  it never receives `GEMINI_API_KEY`, `GOOGLE_API_KEY`, or a static
  service-account key.
- Cloud Storage stores only the synthetic packet, while Pub/Sub carries only a
  case ID and the audit record holds only safe operational summaries.
- Cloud intake accepts only the committed synthetic catalogue and verifies
  Google OIDC identity before assigning a case to that principal. A decision
  is rejected if its identity does not match the case assignment.
- The Firestore local fake exists only for test and demo reproducibility; the
  deployment path uses durable Firestore records.

These controls make it safe to demonstrate the product decision boundary.
They are not a substitute for school-grade authorization, retention, data
minimization, or incident response controls.

### 6.2 Production requirements

The GradeOwl integration must:

1. Reuse existing organization, teaching-assignment, class, subject, and
   section access checks before a user can see or decide a review case.
2. Retrieve source documents only through existing private storage and
   short-lived signed access patterns.
3. Route model calls through the existing AI-service provider boundary and
   production Vertex/WIF identity path; do not introduce static cloud keys or
   client-visible provider keys.
4. Apply strict input size, MIME, URI, and model allowlists before invoking
   a provider.
5. Redact activity summaries and prohibit audit events from storing student
   content, files, prompts, raw model responses, or sensitive request data.
6. Make teacher actions authenticated, authorized, append-only, and scoped to
   the same exam/question resource being reviewed.
7. Define retention, deletion, and access-review behavior before live school
   data is introduced.

### 6.3 Trust boundaries

```mermaid
flowchart LR
    subgraph Trusted school boundary
      T[Authorized teacher]
      G[GradeOwl backend]
      S[Private object storage]
      DB[(GradeOwl database)]
    end

    subgraph Controlled model boundary
      AIS[AI service]
      VX[Vertex AI Gemini]
    end

    T --> G
    G --> S
    G --> DB
    G --> AIS
    AIS --> VX
    VX --> AIS
    AIS --> G
    G --> T
```

The model boundary returns structured evidence recommendations. It does not
receive authority to write grades, mutate database rows, or grant access.

## 7. Reliability and failure handling

### 7.1 Current behavior

| Condition | Current behavior |
| --- | --- |
| Unsupported demo scenario | FastAPI returns `422`. |
| Missing case | FastAPI returns `404`; the worker returns `400` for an unknown message case. |
| Invalid Pub/Sub envelope | Worker returns `400`; Pub/Sub treats it as invalid rather than retrying it. |
| Unconfirmed Pub/Sub publish | Case remains in `PUBLISH_PENDING` with a durable event and can be retried without creating another case. |
| Active processing lease | The worker returns `500` so Pub/Sub redelivers instead of acknowledging concurrent work. |
| Missing Vertex result | The worker returns `500`, records `worker_retry_scheduled`, releases the case to `QUEUED`, and allows redelivery. |
| Worker crash after claim | A redelivery reclaims the case only after its 120-second lease expires. The new claim receives a distinct attempt token, and stale worker writes are rejected. |
| Worker exceeds its claim | Cloud Run caps the worker request at 90 seconds, leaving a 30-second buffer before the 120-second lease can be reclaimed. |
| Duplicate completed delivery | The worker makes no second Vertex call or specialist trace. |
| Local demo restart | The in-memory demonstration adapter resets; deployed Firestore does not. |
| Model uncertainty | The deterministic policy routes low confidence to teacher review. |

### 7.2 Target behavior

The production system should not fail open. Its failure policy should be:

| Failure | Required behavior |
| --- | --- |
| Extraction confidence below policy threshold | Open a review case; do not call it graded. |
| Provider timeout, quota, or invalid structured response | Mark the case retriable, preserve the correlation ID, and show a teacher-safe status. |
| Review worker retry exhaustion | Escalate to a manual review queue with a redacted failure reason. |
| Authorization changes during a pending case | Remove access immediately; return `404` or equivalent non-disclosing behavior. |
| File access failure | Preserve case metadata, prevent reprocessing until a fresh authorized reference is available. |
| Duplicate event delivery | Use idempotency keys keyed to the exam/question/submission/review purpose. |

## 8. Deployment and operations

### 8.1 Hackathon deployment plan

`scripts/provision-hackathon.sh` prepares the isolated
`neuraconcept-rubricops-2026` project in `asia-south1`: required APIs, a
uniform-access packet bucket, Firestore Native database, Pub/Sub topic, and
four dedicated service identities. `scripts/deploy-hackathon.sh` source-builds
two private Cloud Run services, then creates or updates an OIDC-authenticated
Pub/Sub push subscription and a two-minute private Cloud Scheduler sweep for
durable `PUBLISH_PENDING` cases.

The API is first deployed privately, then its observed Cloud Run URL is set as
`RUBRICOPS_API_AUDIENCE` for Cloud Run transport authentication.
`RUBRICOPS_TEACHER_AUDIENCE` is supplied separately as the teacher-facing
Google OIDC client ID. A caller sends its platform ID token in
`X-Serverless-Authorization` for Cloud Run and its teacher token in
`Authorization` for the application verifier. The application uses only the
verified teacher token subject for case ownership and decisions.

The local `gcloud run services proxy` path uses `Authorization` for its own
transport credential. It can therefore forward a verified teacher token in
`X-Teacher-Authorization`; the API applies the same audience verification and
rejects an absent or malformed fallback header.

The deployment scripts accept `--dry-run`, which prints the exact resource
commands without contacting Google Cloud. The observed live run, including
private revisions, durable case transitions, and teacher-created task, is
recorded in [`deployment-proof.md`](deployment-proof.md).

### 8.2 Operational boundaries

| Topic | Prototype decision | Production direction |
| --- | --- | --- |
| Runtime state | Firestore case, event, and task records; local fake only for tests. | GradeOwl-scoped transactional case records. |
| Queueing | Pub/Sub case-ID dispatch to an idempotent private worker. | Existing background-job pattern or an approved durable queue. |
| Model identity | Vertex AI application-default credentials using Gemini 3.7 Flash. | Existing AI-service and production workload-identity path. |
| Object access | Uniform-access synthetic packet bucket. | Existing private GradeOwl storage with short-lived access. |
| Logs | Redacted synthetic audit events and Cloud Run runtime logs. | Redacted structured audit logging and metrics. |
| Scale | Private services capped at two instances. | Idempotent workers, bounded concurrency, and per-organization quotas. |

### 8.3 Observability target

Every production review case should emit:

- a correlation ID shared across GradeOwl, RubricOps, and AI-service calls;
- a lifecycle event for receipt, validation, specialist completion, decision,
  teacher action, retry, and resolution;
- latency, retry, failure-class, and confidence metrics;
- model and prompt-template version identifiers; and
- no raw student answer, file bytes, credentials, or unrestricted reasoning
  text in logs.

Useful initial operational measures are: time from upload to review-ready,
percentage routed to review, re-extraction rate, teacher override rate,
resolution time, and provider failure rate. These are operational measures,
not a substitute for an educational-validity study.

## 9. Testing and verification

The checked-in suite includes focused tests for:

- low-confidence routing to teacher review;
- clear evidence remaining subject to teacher approval;
- specialist topology in the ADK configuration;
- bounded synthetic prompt construction; and
- teacher-decision task creation and validation;
- verified OIDC principal extraction and case-assigned decision enforcement;
- case API composition and synthetic lifecycle trace;
- Pub/Sub envelope validation; and
- deployment-script dry runs, least-privilege roles, private services, and
  authenticated push configuration.

Live verification remains a synthetic-only integration run. It must prove that
Vertex Gemini 3.7 Flash can execute the configured ADK topology, Pub/Sub can
reach the worker, and Firestore receives the safe audit records without
sending school data. GradeOwl integration still needs authorization tests for
every resource scope and an end-to-end run against disposable infrastructure.

## 10. Integration roadmap

### Phase 0 — Preserve the prototype boundary

- Keep all demo fixtures synthetic.
- Keep the standalone Cloud Run service free of production keys and school
  data.
- Maintain an explicit disclosure that deterministic demo output is not a
  live model result.

### Phase 1 — GradeOwl review-case foundation

- Add a `ReviewCase` and redacted `ReviewCaseEvent` model to the GradeOwl
  backend.
- Scope every case to its organization, exam, question, submission, and
  authorized teacher assignment.
- Add authenticated list, detail, and decision endpoints to the existing
  GradeOwl API proxy flow.

### Phase 2 — Safe orchestration

- Convert the two specialist checks into structured outputs through the AI
  service.
- Enforce schemas, provider/model allowlists, timeouts, retries, and a
  safe-failure-to-review policy.
- Record model/prompt-template version metadata and redacted rationale only.

### Phase 3 — Asynchronous processing

- Trigger cases from existing assessment ingestion and rubric workflows.
- Process queued cases idempotently, with bounded retry and a manual fallback.
- Give teachers a real review inbox and notification/follow-up behavior that
  respects organization authorization.

### Phase 4 — Pilot validation

- Run only after the applicable privacy and school-agreement gates are met.
- Measure operational outcomes such as time saved and override rate.
- Treat feedback as an evaluation input, never as permission to remove the
  teacher approval boundary.

## 11. Decisions and open questions

| Decision | Status | Rationale |
| --- | --- | --- |
| Teacher remains final decision-maker. | Decided. | Assessment evidence can be incomplete or ambiguous. |
| Standalone demo is synthetic-only. | Decided. | Supports reproducibility without exposing student data. |
| Production integration reuses GradeOwl rather than becoming a new platform. | Decided. | Avoids duplicate identity, storage, access-control, and lifecycle systems. |
| Durable queue technology. | Open. | Choose the existing GradeOwl background-work pattern or an approved queue after examining deployment constraints. |
| Exact confidence thresholds by task and subject. | Open. | Must be calibrated against an authorized evaluation set, not hard-coded from the demo's 0.80 value. |
| Teacher notifications and assignment policy. | Open. | Must respect organization, class, subject, and section scope. |
| Review-case retention and deletion schedule. | Open. | Requires privacy and school-agreement decisions before live data. |

## 12. Non-goals

RubricOps does not:

- promise fully autonomous grading;
- infer a score when evidence is incomplete;
- replace GradeOwl's exam lifecycle, storage, identity, or access control;
- retain or train on real student data in the hackathon prototype;
- expose secrets or model credentials to a browser; or
- use an audit log as a store for raw learner content.

## 13. Repository map

```text
app/
  assessment.py      # deterministic assessment routing and event trace
  agent.py           # Google ADK orchestration and specialist definitions
  adk_runtime.py     # Vertex Gemini execution path
  cloud.py           # Cloud Storage and Pub/Sub adapters
  domain.py          # immutable case, event, task, and decision contracts
  repository.py      # in-memory and Firestore case repositories
  services.py        # intake, worker, and teacher-loop services
  main.py            # FastAPI case API and browser demo
  worker_main.py     # authenticated Pub/Sub worker endpoint
docs/
  architecture.md    # this document
  demo-script.md     # four-minute recording plan
  demo-narration.txt # narration source for rendered demo video
scripts/
  render-demo-video.sh
  provision-hackathon.sh
  deploy-hackathon.sh
architecture.png     # submitted Devpost architecture diagram
rubricops-ambiguous-trace.png # captured synthetic specialist trace
```

## 14. References within this repository

- [README](../README.md) — reproducible setup and private deployment commands.
- [Demo script](demo-script.md) — the intended four-minute walkthrough.
- [ADK topology](../app/agent.py) — executable specialist configuration.
- [Case services](../app/services.py) — executable intake, worker, and
  teacher-decision behavior.

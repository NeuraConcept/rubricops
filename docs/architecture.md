# RubricOps architecture

**Status:** Hackathon prototype architecture and GradeOwl integration design  
**Data classification:** Synthetic data only in the current prototype  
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

### 3.1 Current prototype

```mermaid
flowchart LR
    U[Teacher / judge browser] --> API[FastAPI demo API]
    API --> P[Deterministic packet workflow]
    P --> EQ[Evidence-quality specialist trace]
    P --> RA[Rubric-alignment specialist trace]
    EQ --> O[Orchestrator decision]
    RA --> O
    O --> Q[Ephemeral teacher-review queue]
    U -->|approve evidence or request re-extraction| Q

    API -. optional synthetic-only run .-> ADK[Google ADK runner]
    ADK --> G[Gemini 3.5 Flash]
    API --> CR[Cloud Run demo service]
```

The browser interface uses a deterministic route so that the safety boundary
is reproducible without model credentials. The optional ADK runtime is a
separate, synthetic-only execution path that calls Gemini 3.5 Flash when a
local `GEMINI_API_KEY` is explicitly supplied. It is intentionally not
enabled in the Cloud Run demo service.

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

| Component | Location | Responsibility | Current limitation |
| --- | --- | --- | --- |
| Demo API | `app/main.py` | Serves the browser page and demo/job endpoints. | No authentication; appropriate only for synthetic demo traffic. |
| Deterministic workflow | `app/assessment.py` | Produces a reproducible specialist trace and a bounded next action. | Uses a confidence threshold rather than extracted document evidence. |
| Review queue | `app/jobs.py` | Holds synthetic jobs and records a teacher decision as an audit event. | In-memory only; all jobs disappear on restart. |
| ADK topology | `app/agent.py` | Defines a parent triage agent with two specialist sub-agents. | No production tool connections or durable session state. |
| Live ADK runtime | `app/adk_runtime.py` | Runs the topology against Gemini for an explicitly authorized synthetic packet. | Local opt-in only; no retry, budget policy, or durable audit record. |
| Browser demo | `app/main.py` | Shows the trace and enables two sample teacher decisions. | It is a compact demo UI, not a production teacher workspace. |
| Container | `Dockerfile` | Packages FastAPI and dependencies for Cloud Run. | Does not inject a model credential by design. |

### 4.2 Specialist topology

`assessment_triage` is the parent ADK agent. It contains two bounded
sub-agents, all configured for Gemini 3.5 Flash:

| Agent | Input | Output responsibility | Prohibited action |
| --- | --- | --- | --- |
| `evidence_quality_specialist` | Extraction-confidence and supplied packet evidence | State whether evidence is sufficient to act on. | Finalizing a grade or changing a learner record. |
| `rubric_alignment_specialist` | Question, expected answer, and response | Flag absent or conflicting rubric evidence. | Finalizing a grade or changing a learner record. |
| `assessment_triage` | The packet and specialist context | Recommend one bounded next action with a reason. | Inventing absent facts, finalizing a grade, or changing a learner record. |

The deterministic path mirrors this topology in its event sequence:

```text
intake
  -> evidence_quality_specialist
  -> rubric_alignment_specialist
  -> orchestrator
  -> teacher
```

This makes the demo legible, but it must not be mistaken for a claim that the
deterministic path calls the model. Only `run_synthetic_triage()` invokes the
ADK runner and Gemini.

### 4.3 Current request flow

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI API
    participant W as Deterministic workflow
    participant Q as In-memory queue

    B->>A: POST /api/demo-job {scenario}
    A->>W: create synthetic assessment packet
    W->>W: intake and specialist checks
    W->>W: choose teacher-review action
    A->>Q: create ephemeral job
    A-->>B: job ID, status, trace, next action
    B->>A: POST /api/jobs/{id}/teacher-decision
    A->>Q: append teacher audit event
    A-->>B: updated trace; finalized=false
```

The two built-in scenarios are:

| Scenario | Confidence | Result | Next action |
| --- | ---: | --- | --- |
| `ambiguous` | 0.47 | `needs_teacher_review` | `review_extraction` |
| `clear` | 0.98 | `ready_for_teacher_approval` | `approve_or_correct` |

Both remain `finalized=false`.

### 4.4 API contract

| Endpoint | Purpose | Key response fields | Failure behavior |
| --- | --- | --- | --- |
| `GET /health` | Process health probe. | `status` | Intended for runtime health checks. |
| `POST /api/demo-job` | Creates a synthetic review job. | `id`, `status`, `next_action`, `finalized`, `events` | `422` for a scenario other than `ambiguous` or `clear`. |
| `GET /api/jobs/{job_id}` | Retrieves an ephemeral synthetic job. | Full job trace. | `404` for an unknown job. |
| `POST /api/jobs/{job_id}/teacher-decision` | Records an allowed teacher decision. | Updated job trace, `teacher_decision`. | `404` for unknown job; request validation rejects unsupported decisions. |

The teacher-decision request permits only `approve_evidence` and
`request_reextraction`. It creates an audit event, sets
`teacher_decision_recorded`, sets `next_action` to `none`, and retains
`finalized=false`.

## 5. Data model and state

### 5.1 Implemented structures

```text
AssessmentPacket
  question: str
  expected_answer: str
  student_answer: str
  extraction_confidence: float

AssessmentJob
  id: UUID string
  status: str
  next_action: str
  finalized: bool
  events: list[AgentEvent]
  teacher_decision: optional str

AgentEvent
  actor: str
  reason: str
```

`AssessmentJobStore` is a process-local dictionary. This is correct for a
small synthetic demo because it contains no protected data and makes reset
behavior obvious. It is not a durable queue, shared state mechanism, or
production audit store.

### 5.2 State model

```mermaid
stateDiagram-v2
    [*] --> packet_validated
    packet_validated --> specialist_checks
    specialist_checks --> needs_teacher_review: confidence < 0.80
    specialist_checks --> ready_for_teacher_approval: confidence >= 0.80
    needs_teacher_review --> teacher_decision_recorded: teacher requests re-extraction
    ready_for_teacher_approval --> teacher_decision_recorded: teacher approves or corrects
    teacher_decision_recorded --> [*]

    note right of needs_teacher_review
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
- The Cloud Run demo does not contain `GEMINI_API_KEY`.
- The optional live model path requires an explicit local environment key.
- The review queue is intentionally volatile, avoiding persistence of demo
  content.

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
| Missing synthetic job | FastAPI returns `404`. |
| Missing live model response | `run_synthetic_triage()` raises `RuntimeError`. |
| Missing model credentials | The optional live path fails; the deterministic demo remains usable. |
| Demo service restart | In-memory jobs are cleared. |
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

### 8.1 Hackathon deployment

RubricOps is containerized with Python 3.12, FastAPI, Uvicorn, and Google ADK.
It is built through Google Cloud Build into a dedicated Artifact Registry
repository and deployed to Cloud Run in `asia-south1` under the isolated
`neuraconcept-rubricops-2026` project.

The service has been configured as a private Cloud Run service because an
organization policy prevents anonymous invokers. This is intentional and
should not be changed merely to make a demo link public. The hackathon proof
uses the public source, architecture diagram, Cloud deployment record, and
demo video rather than exposing a model-backed endpoint.

### 8.2 Operational boundaries

| Topic | Prototype decision | Production direction |
| --- | --- | --- |
| Runtime state | In-memory process state. | Transactional GradeOwl database tables. |
| Queueing | Direct request execution. | Existing background-job pattern or an approved durable queue. |
| Model identity | Local opt-in `GEMINI_API_KEY` for synthetic verification. | Vertex AI through the existing AI service and workload identity. |
| Object access | No external files. | Existing private GradeOwl storage with short-lived access. |
| Logs | Container/runtime logs and synthetic event trace. | Redacted structured audit logging and metrics. |
| Scale | Single small demonstration service. | Idempotent workers, bounded concurrency, and per-organization quotas. |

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

The prototype includes focused tests for:

- low-confidence routing to teacher review;
- clear evidence remaining subject to teacher approval;
- specialist topology in the ADK configuration;
- bounded synthetic prompt construction; and
- teacher-decision recording and unknown-job behavior.

The live ADK check is a manual, synthetic-only integration run. It verifies
that Gemini 3.5 Flash can execute the configured ADK topology without sending
school data. Production verification must add integration tests that mock
providers, authorization tests for every resource scope, idempotency tests,
and end-to-end tests against disposable non-production infrastructure.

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
  agent.py           # Google ADK orchestrator and specialist definitions
  adk_runtime.py     # opt-in Gemini/ADK synthetic execution path
  jobs.py            # in-memory synthetic review queue and teacher decision
  main.py            # FastAPI API and compact browser demo
docs/
  architecture.md    # this document
  demo-script.md     # four-minute recording plan
  demo-narration.txt # narration source for rendered demo video
scripts/
  render-demo-video.sh
architecture.png     # submitted Devpost architecture diagram
rubricops-ambiguous-trace.png # captured synthetic specialist trace
```

## 14. References within this repository

- [README](../README.md) — local setup, live ADK verification, and Cloud Run
  deployment command.
- [Demo script](demo-script.md) — the intended four-minute walkthrough.
- [ADK topology](../app/agent.py) — executable specialist configuration.
- [Synthetic review queue](../app/jobs.py) — current teacher-decision behavior.

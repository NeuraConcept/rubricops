# RubricOps

RubricOps is a synthetic-only, teacher-supervised assessment-operations
workflow for the All Things Agentic Hackathon. It turns ambiguous assessment
evidence into a durable review case and a bounded next task. It never
finalizes a grade, alters a learner record, or processes real student data.

## What happens to a packet

```text
synthetic packet
  -> Cloud Storage object
  -> Firestore `PUBLISH_PENDING` case + intake audit event
  -> Pub/Sub message containing only the case ID
  -> private Cloud Run worker
  -> Google ADK orchestrator on Vertex AI Gemini 3.7 Flash
  -> evidence quality, rubric alignment, and escalation specialists
  -> teacher review or teacher approval
  -> durable follow-up task + audit timeline
```

The policy outcome is deterministic and intentionally non-finalizing. The
Vertex run is a bounded specialist operation whose response is not saved; the
audit trail contains only short safe summaries, actor names, timestamps, and
case IDs.

Cloud intake accepts only a committed fixture ID (`ambiguous` or `clear`), not
caller-supplied question or response text. Teacher decisions require a
verified Google OIDC identity, and each case is assigned to the principal that
created it. The audit event records the immutable Google subject, not a
browser-provided display name.

## Reproducible testing

The default suite makes no cloud or model call. It uses committed synthetic
fixtures and in-memory adapters for Cloud Storage, Pub/Sub, Firestore, and
Vertex execution.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The local API exposes two deterministic fixtures:

- `POST /api/demo-cases/ambiguous` returns an `AWAITING_TEACHER_REVIEW` case.
- `POST /api/demo-cases/clear` returns an `AWAITING_TEACHER_APPROVAL` case.
- `POST /api/demo-cases/{case_id}/teacher-decisions` accepts either
  `request_reextraction` or `approve_evidence` plus a teacher note, then
  creates an open follow-up task while retaining `finalized: false`.

The compatibility endpoint `POST /api/demo-job` deliberately returns `410` so
the older ephemeral workflow cannot be confused with the durable case flow.

If a Pub/Sub publish cannot be confirmed, the case remains
`PUBLISH_PENDING`, records `dispatch_unconfirmed`, and can be retried through
`POST /api/cases/{case_id}/dispatch`. A private Cloud Scheduler job also calls
the worker's bounded dispatch sweep every two minutes. The worker handles
duplicate delivery, releases transient failures to `QUEUED`, and reclaims only
an expired processing lease. Each claim receives a unique attempt token, so a
late worker cannot write after its lease has been reclaimed. The deployment
caps Cloud Run requests at 90 seconds, below the 120-second processing lease.

## Prepare the private Cloud Run workflow

RubricOps uses an isolated project and Google application-default credentials.
It never needs a browser-visible key, an API key, or a static service-account
key in Cloud Run.

```bash
scripts/provision-hackathon.sh neuraconcept-rubricops-2026 asia-south1 --dry-run
scripts/deploy-hackathon.sh neuraconcept-rubricops-2026 asia-south1 --dry-run
```

After reviewing the dry run, set the OIDC audience that the teacher-facing
client uses, then remove `--dry-run` to provision and deploy:

```bash
export RUBRICOPS_TEACHER_AUDIENCE=<teacher-client-id>.apps.googleusercontent.com
scripts/provision-hackathon.sh neuraconcept-rubricops-2026 asia-south1
scripts/deploy-hackathon.sh neuraconcept-rubricops-2026 asia-south1
```

The scripts create two private Cloud Run services, a regional Firestore
database, a uniform-access packet bucket, a Pub/Sub topic and authenticated
push subscription, a Cloud Scheduler dispatch sweep, and four dedicated
least-privilege service identities.

Both services receive only the configuration below:

```text
GOOGLE_GENAI_USE_VERTEXAI=TRUE
GOOGLE_CLOUD_PROJECT=<isolated project>
GOOGLE_CLOUD_LOCATION=global
RUBRICOPS_MODEL_ID=gemini-3.7-flash
RUBRICOPS_API_AUDIENCE=<private Cloud Run API URL>
RUBRICOPS_TEACHER_AUDIENCE=<Google OIDC client ID for teacher actions>
```

`RUBRICOPS_API_AUDIENCE` protects Cloud Run transport access. The separate
teacher audience verifies the caller retained in the application
`Authorization` header, so a teacher can never be confused with a worker or
transport identity.

For an authenticated local Cloud Run proxy test, the proxy reserves
`Authorization` for transport IAM. Send the verified teacher token in
`X-Teacher-Authorization: Bearer <token>` instead; RubricOps verifies that
header with the same teacher audience and rejects malformed values.

`global` is deliberately limited to this synthetic standalone demonstration.
It does not change GradeOwl's production regional configuration or authorize
RubricOps to receive school data.

## Deployment evidence

The deployment scripts are checked in and dry-run tested. The observed private
resource IDs and revisions, authenticated synthetic case, specialist trace,
and teacher-created follow-up task are recorded in
[`docs/deployment-proof.md`](docs/deployment-proof.md). A continuous demo
recording remains the final submission artifact; the exact unedited recording
runbook and narration are in [`docs/demo-script.md`](docs/demo-script.md).

## Competition disclosure

This is a new standalone project. The demonstration uses synthetic assessment
packets only. Google ADK coordinates three bounded specialists through Vertex
AI Gemini 3.7 Flash, while deterministic policy ensures each case ends with a
teacher-controlled next action rather than a grade.

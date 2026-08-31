# RubricOps: final four-minute demo script

**Recording rule:** make one continuous screen recording. The cloud case must
be a new `ambiguous` synthetic fixture created during this take. Do not present
the local in-memory browser simulation as the deployed workflow.

## Before pressing record

Open the architecture diagram in one browser tab and Google Cloud Console in
another, signed in to `neuraconcept-rubricops-2026`. In Terminal 1, start the
private API proxy and leave it running:

```bash
gcloud run services proxy rubricops-api \
  --project neuraconcept-rubricops-2026 --region asia-south1 --port 18085
```

In Terminal 2, prepare these values but do not create a case until recording
has started:

```bash
export DEMO_TOKEN="$(gcloud auth print-identity-token)"
export DEMO_API=http://127.0.0.1:18085
```

The proxy uses `Authorization` for Cloud Run transport IAM. The application
verifies the teacher identity sent in `X-Teacher-Authorization`.

## Recording script

| Time | What to show | What to say |
| --- | --- | --- |
| 0:00-0:25 | The updated architecture diagram. | "Teachers do not receive neat grading prompts. They receive scans, answer keys, rubrics, and exceptions. RubricOps turns uncertain evidence into a traceable case and gives the teacher the next decision." |
| 0:25-0:45 | Google Cloud Console: the private `rubricops-api` and `rubricops-worker` Cloud Run services; then the architecture's lower cloud flow. | "This is a deployed asynchronous workflow. The API stores a synthetic packet in Cloud Storage. Pub/Sub carries only a case ID to a private Cloud Run worker. Firestore keeps the case and audit history. The worker uses Google ADK with Gemini 3.7 Flash through Vertex AI." |
| 0:45-1:15 | Terminal 2. Create the actual cloud case with the command below. Read the returned `case_id`, `packet_uri`, `QUEUED` state, and Pub/Sub message ID. | "I am submitting one deliberately ambiguous synthetic packet. Its extraction confidence is only 0.47. This creates a durable case, stores the packet, and queues an asynchronous job; the browser or request does not need to wait for the work to finish." |
| 1:15-1:40 | Pub/Sub topic/subscription in Console, then return to Terminal 2 and poll the case using the command below. | "Pub/Sub delivers the case ID to the worker. The worker reads the stored packet under its own service identity. The case and its audit history survive refreshes, retries, and worker restarts." |
| 1:40-2:25 | The returned case JSON after `specialist_trace` and `vertex_adk_completed` appear. Point to evidence quality, rubric alignment, escalation, orchestrator, and `AWAITING_TEACHER_REVIEW`. | "The evidence-quality specialist sees the 0.47 confidence. Rubric alignment checks whether the supplied material supports a safe action. Escalation applies the hard policy boundary: uncertainty goes to a teacher; a score is never invented. The ADK orchestrator records the specific next action." |
| 2:25-3:05 | Terminal 2. Submit the teacher decision below, then show its `REEXTRACTION_REQUESTED` result and `follow_up_task`. | "The teacher requests re-extraction and adds a note. This is not a decorative approval button. It writes a durable teacher decision and creates the next re-extraction task for the workflow to process." |
| 3:05-3:35 | The resulting case JSON: case status, audit events, and the open task. Then Firestore Console with the `cases` collection and the Cloud Scheduler job. | "Here is the durable audit: intake, queue dispatch, worker claim, each specialist summary, the teacher decision, and the follow-up task. Cloud Scheduler also runs an authenticated outbox-recovery sweep, so a saved case can be republished after a dispatch failure." |
| 3:35-4:00 | Cloud Run worker revision/configuration in Console, then return to the architecture safety boundary. | "The worker is private and configured for Vertex AI Gemini 3.7 Flash. This demo uses only synthetic data. RubricOps makes uncertainty visible, routes it to the teacher, and creates the next piece of work without finalizing a learner grade." |

## Commands to run during the take

Create the case, copying the returned `case_id` into `CASE_ID`:

```bash
curl --silent --show-error "$DEMO_API/api/cases" \
  -H "X-Teacher-Authorization: Bearer $DEMO_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"fixture_id":"ambiguous"}'
export CASE_ID='<copy the returned case_id>'
```

Poll until the case includes `vertex_adk_completed` and
`AWAITING_TEACHER_REVIEW`:

```bash
curl --silent --show-error "$DEMO_API/api/cases/$CASE_ID" \
  -H "X-Teacher-Authorization: Bearer $DEMO_TOKEN"
```

Record the teacher decision:

```bash
curl --silent --show-error "$DEMO_API/api/cases/$CASE_ID/teacher-decisions" \
  -X POST \
  -H "X-Teacher-Authorization: Bearer $DEMO_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"decision":"request_reextraction","note":"Synthetic packet requires teacher-requested re-extraction."}'
```

## Recording checklist

- Keep the Cloud Run, Pub/Sub, Firestore, and Cloud Scheduler console tabs
  ready before starting; no cut is needed to wait for a console page.
- Use the live case ID and statuses shown on screen. Do not read any command
  placeholder aloud.
- Pause briefly after each response so viewers can read it; do not cut, speed
  up, or overlay a result afterward.
- If Vertex execution or Pub/Sub delivery fails, restart the entire take after
  the service has recovered. Do not conceal a failure in the middle of the
  recording.
- The final spoken sentence must match the visible case state. A case is
  awaiting teacher action, re-extraction, or evidence-approved; it is never a
  finalized grade.

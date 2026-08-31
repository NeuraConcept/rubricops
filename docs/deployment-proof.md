# RubricOps live deployment proof

Recorded 2026-08-31 UTC from the isolated Google Cloud project
`neuraconcept-rubricops-2026`. This record covers synthetic assessment packets
only; no student or school data was used.

## Private resources observed

| Resource | Observed configuration |
| --- | --- |
| Firestore Native | `(default)` database in `asia-south1`, pessimistic concurrency; the `cases(status ASC, created_at ASC)` outbox index is `READY`. |
| Packet storage | `gs://neuraconcept-rubricops-2026-rubricops-packets` in `ASIA-SOUTH1`, uniform bucket-level access and enforced public-access prevention. |
| Intake API | Private Cloud Run service `rubricops-api`, revision `rubricops-api-00008-whn`, at `https://rubricops-api-6myau6dvmq-el.a.run.app`. An anonymous request to `/health` returned `403`. |
| Triage worker | Private Cloud Run service `rubricops-worker`, revision `rubricops-worker-00004-xp6`, at `https://rubricops-worker-6myau6dvmq-el.a.run.app`. |
| Async dispatch | Topic `rubricops-case-intake`; subscription `rubricops-worker-push` pushes only to `/tasks/triage` using `rubricops-pubsub-invoker` OIDC with the private worker URL as its audience. |
| Outbox recovery | Enabled Cloud Scheduler job `rubricops-dispatch-outbox`, schedule `*/2 * * * *` UTC, authenticated as `rubricops-scheduler-invoker` to the worker's `/tasks/retry-dispatches` endpoint. |
| Model configuration | The deployed worker configuration sets `GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `GOOGLE_CLOUD_LOCATION=global`, and `RUBRICOPS_MODEL_ID=gemini-3.7-flash`. |

## Authenticated synthetic case

The following case was submitted through the private API using the local
`gcloud run services proxy` path. That proxy uses transport IAM; the verified
teacher token was supplied in `X-Teacher-Authorization`, which the API checks
against its separate teacher audience.

```text
case_id:       e2807f26-73df-401b-b528-3990e21ff59b
fixture:       ambiguous
packet object: gs://neuraconcept-rubricops-2026-rubricops-packets/cases/e2807f26-73df-401b-b528-3990e21ff59b/input.json
```

The API returned `QUEUED` after writing the packet, recording
`intake_accepted`, and receiving Pub/Sub message ID `21114211314512318`.
The live worker then recorded, in order:

```text
worker_claimed
specialist_trace / evidence_quality_specialist
specialist_trace / rubric_alignment_specialist
specialist_trace / escalation_specialist
specialist_trace / orchestrator
vertex_adk_completed
```

The completed triage state was `AWAITING_TEACHER_REVIEW` with next action
`review_extraction`. The evidence-quality specialist recorded the synthetic
0.47 extraction confidence as below the 0.80 policy threshold; no grade was
issued.

## Teacher decision closes the loop

An authenticated teacher decision of `request_reextraction` changed the same
case to `REEXTRACTION_REQUESTED` with next action `reextract_packet`. Firestore
also contains the `teacher_decision_recorded` and `follow_up_task_created`
events and the open task below:

```text
task_id:   da558df4-b2e9-4a74-afde-5c65e694ec9b
task_type: REEXTRACT_PACKET
status:    OPEN
```

This proves the demo does not stop at a JSON assessment response: the teacher
action is durable and creates the next explicit operational task.

## Video evidence path

For the final unedited recording, start a fresh synthetic `ambiguous` case and
show: the private `403` boundary, the queued API response, the worker's
specialist trace, the teacher re-extraction action, the resulting open task,
and the resource configuration above. The local browser walkthrough remains a
clearly labelled in-memory simulation; this record is the Cloud Run, Pub/Sub,
Firestore, and Vertex configuration evidence.

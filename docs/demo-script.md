# RubricOps: final four-minute demo script

**Recording rule:** make one continuous screen recording after the Cloud
Storage, Pub/Sub, Cloud Run, Firestore, and Vertex AI workflow is deployed.
Use only the synthetic packet committed for the demo. Do not say a service,
model call, or case transition occurred unless it is visible in the recording.

| Time | What to show | What to say |
| --- | --- | --- |
| 0:00-0:25 | RubricOps dashboard with a waiting case queue. | "Teachers do not receive neat grading prompts. They receive scans, answer keys, rubrics, and exceptions. The hard part is deciding whether the evidence is safe to act on. RubricOps turns that handoff into a traceable case, then gives the teacher the next decision." |
| 0:25-0:50 | Architecture panel or live status bar: Cloud Storage, Pub/Sub, worker, Firestore, Vertex AI. | "This is an asynchronous workflow. A synthetic packet goes to Cloud Storage. Pub/Sub carries a small job message to a Cloud Run worker. Firestore keeps the case and its audit history, so nothing depends on one browser session. The worker calls Gemini through Vertex AI for bounded analysis." |
| 0:50-1:20 | Choose and upload the synthetic ambiguous packet. Show its filename, case ID, and `QUEUED` state. | "I will upload one deliberately ambiguous synthetic packet. The question and expected answer are clear, but the response extraction is only 0.47 confident. Uploading creates case [read the case ID on screen]. The packet is stored, the case is queued, and the browser can safely move on." |
| 1:20-1:45 | Job status changes: Pub/Sub accepted, worker started, source read. | "The job has left the request path. Pub/Sub delivered it to the worker, and the worker has read the stored packet. If a worker retries, the case ID and audit trail remain the same. That separation matters because an assessment workflow should survive a refresh or a delayed model call." |
| 1:45-2:25 | Specialist trace. Point to each result in order. | "Now the case trace is visible. The evidence-quality specialist sees the low extraction confidence. The rubric-alignment specialist checks whether the supplied evidence supports a safe recommendation. The escalation specialist applies the policy boundary: uncertainty goes to a teacher; no score is invented. The ADK orchestrator records the next action: re-extract this response." |
| 2:25-3:05 | Teacher decision panel. Select **Request re-extraction**, add a short note, and confirm. Then show the new follow-up task. | "The teacher can see both the reason and the proposed action. I am requesting re-extraction and adding this note. This is not a decorative approval button. It writes a teacher decision to the case and creates a new re-extraction task for the workflow to process. A clear packet can instead be approved as evidence, but neither path finalizes a learner grade." |
| 3:05-3:30 | Firestore audit panel with intake, dispatch, specialist outcomes, decision, and follow-up task. | "Here is the durable audit trail: intake, queue dispatch, worker processing, each specialist outcome, the teacher decision, and the follow-up task. It records enough operational context to explain the case without exposing a hidden chain of thought or changing a student record." |
| 3:30-3:50 | Cloud Run service details and Vertex AI configuration/proof page or terminal command output. | "This is the deployed Cloud Run service. The worker uses Google ADK with Gemini through Vertex AI. The app uses synthetic data for this demonstration, and the public repository contains the architecture, deployment instructions, and test commands." |
| 3:50-4:00 | Return to case showing `RE-EXTRACTION REQUESTED` and its follow-up task ID. | "RubricOps makes the uncertain part of assessment visible, routes it to the right person, and creates the next piece of work. The teacher remains in control of the academic decision." |

## Recording checklist

- Start with the browser already signed in and the Cloud Run service warm.
- Keep the case queue, trace, and audit panels expanded before recording.
- Use the actual case ID and statuses shown on screen. Do not read the bracketed
  placeholder in the script.
- Pause briefly after each state change so viewers can read it; do not cut,
  speed up, or overlay a result afterward.
- If the Vertex call fails or the worker retries, restart the take after the
  service has recovered. Do not conceal a failure in the middle of the take.
- The final spoken sentence must match the visible state. A case is either
  awaiting teacher action, re-extraction, or evidence-approved; it is never a
  finalized grade.

# RubricOps: Four-minute demo script

Use the local browser demo with synthetic data. Keep the Cloud Run service page
or `gcloud run services describe rubricops --region asia-south1 --project
neuraconcept-rubricops-2026` visible for the deployment proof segment.

## 0:00–0:30 — The assessment operations problem

“Teachers do not receive neat grading prompts. They receive question papers,
answer keys, handwritten responses, rubric criteria and exceptions in different
formats. When any of that evidence is incomplete, a single opaque score is the
wrong thing to automate. RubricOps turns that messy handoff into a reviewable
operational workflow.”

## 0:30–1:10 — The control boundary

Show the RubricOps landing page. Point to the explicit promise that no student
record changes and no grade is finalized. Explain that this is intentional:
RubricOps prepares a bounded next action, while a teacher retains the decision.

## 1:10–2:00 — Ambiguous packet

Click **Run ambiguous packet**. Show the output and narrate it directly:

“This synthetic response looks plausible, but its extraction confidence is only
0.47. Intake creates a traceable packet. The evidence-quality specialist flags
the confidence problem, the rubric-alignment specialist checks whether there is
enough evidence to proceed, and the orchestrator routes the case to
`review_extraction`. It does not invent a score.”

## 2:00–2:35 — Clear packet still requires approval

Click **Run clear packet**. Highlight that the job becomes
`ready_for_teacher_approval`, not finalized. Explain that the workflow reduces
teacher effort without silently converting a recommendation into a learner
record.

## 2:35–3:15 — Google technology

Show `app/agent.py` and `app/adk_runtime.py` in the public GitHub repository.
Explain that the Google ADK orchestrator coordinates the evidence-quality and
rubric-alignment specialists, all configured for Gemini 3.5 Flash. Show the
live-ADK verification command in the README, emphasizing that the recorded
demo uses synthetic input only.

## 3:15–3:40 — Cloud proof and reproducibility

Show the Cloud Run service or the deploy command and service URL. State that
the prototype is deployed to Google Cloud Run. Then show the README’s local
setup and test commands so the workflow can be reproduced without access to
student data.

## 3:40–4:00 — Close

“RubricOps does not pretend assessment decisions are risk-free. It makes the
evidence, uncertainty and next action visible, then puts the teacher in charge
of the final decision. That is how assessment automation can be genuinely
useful in a school workflow.”

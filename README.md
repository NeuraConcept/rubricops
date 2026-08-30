# RubricOps

RubricOps is a teacher-supervised assessment-operations agent built for the All Things Agentic Hackathon.

It demonstrates how a specialist-agent workflow can turn an ambiguous, synthetic assessment packet into a traceable teacher-review queue. It does not finalize grades or use real student data.

The demo records a teacher's next step—approve evidence or request
re-extraction—as a new audit event. That action closes the review loop without
ever converting an automated recommendation into a finalized grade.

## Architecture

```text
Synthetic packet -> intake validation -> evidence-quality specialist
                                  |    -> rubric-alignment specialist
                                  `--> ADK orchestrator -> teacher approval queue
                                                   |
                                                   `-> Gemini 3.5 Flash

Browser -> FastAPI on Cloud Run -> deterministic demo workflow
```

## Run locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest -q
.venv/bin/uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`, then run the ambiguous packet. The interface displays the traceable decision that routes low-confidence extraction to a teacher.

## Verify the live ADK path

The public demo deliberately uses deterministic fixtures. To exercise the same
orchestrator through Gemini 3.5 Flash, set `GEMINI_API_KEY` locally and run:

```bash
.venv/bin/python -c "import asyncio; from app.assessment import AssessmentPacket; from app.adk_runtime import run_synthetic_triage; print(asyncio.run(run_synthetic_triage(AssessmentPacket(question='Solve 3x + 4 = 19.', expected_answer='x = 5', student_answer='x = 5', extraction_confidence=0.98))))"
```

Use synthetic or explicitly authorized evidence only. The live path returns a
bounded recommendation; it does not finalize a grade or alter a learner record.

## Deploy to Cloud Run

```bash
gcloud run deploy rubricops \
  --source . \
  --region asia-south1 \
  --project neuraconcept-rubricops-2026 \
  --allow-unauthenticated \
  --min-instances 0 \
  --max-instances 1 \
  --memory 512Mi
```

## Competition disclosure

This is a new standalone project. Its demo uses only synthetic assessment data. The project contains a Google ADK orchestrator with two bounded Gemini 3.5 Flash specialists; the deterministic demo lets judges reproduce the teacher-control boundary without requiring model credentials.

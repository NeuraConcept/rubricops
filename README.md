# RubricOps

RubricOps is a teacher-supervised assessment-operations agent built for the All Things Agentic Hackathon.

It demonstrates how a specialist-agent workflow can turn an ambiguous, synthetic assessment packet into a traceable teacher-review queue. It does not finalize grades or use real student data.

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

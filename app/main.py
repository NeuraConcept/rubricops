from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.assessment import AssessmentPacket, run_assessment_job

app = FastAPI(title="RubricOps", version="0.1.0")


class DemoRequest(BaseModel):
    scenario: str


def demo_packet(scenario: str) -> AssessmentPacket:
    if scenario == "ambiguous":
        return AssessmentPacket(
            question="Solve 3x + 4 = 19.",
            expected_answer="x = 5",
            student_answer="x = 5, because 3x = 15",
            extraction_confidence=0.47,
        )
    if scenario == "clear":
        return AssessmentPacket(
            question="Solve 3x + 4 = 19.",
            expected_answer="x = 5",
            student_answer="x = 5",
            extraction_confidence=0.98,
        )
    raise HTTPException(status_code=422, detail="scenario must be ambiguous or clear")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/demo-job")
def create_demo_job(request: DemoRequest) -> dict:
    result = run_assessment_job(demo_packet(request.scenario))
    return {
        "status": result.status,
        "next_action": result.next_action,
        "finalized": result.finalized,
        "events": [{"actor": event.actor, "reason": event.reason} for event in result.events],
    }


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return """<!doctype html>
<html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">
<title>RubricOps | Teacher-supervised assessment operations</title>
<style>body{font-family:system-ui,sans-serif;background:#07131f;color:#edf6ff;max-width:850px;margin:0 auto;padding:44px 24px}h1{font-size:3rem;margin-bottom:8px}.eyebrow{color:#85d6c7;text-transform:uppercase;letter-spacing:.1em}.card{background:#102537;border:1px solid #214459;border-radius:16px;padding:24px;margin-top:24px}button{background:#85d6c7;color:#07131f;border:0;border-radius:8px;font-weight:700;padding:12px 16px;margin-right:8px;cursor:pointer}pre{white-space:pre-wrap;background:#061019;padding:18px;border-radius:10px;min-height:110px}.note{color:#b9cad8}</style></head>
<body><p class=\"eyebrow\">All Things Agentic Hackathon · synthetic demo</p><h1>RubricOps</h1><p>Specialist agents turn ambiguous assessment packets into teacher-approved next actions.</p>
<div class=\"card\"><h2>Show the decision boundary</h2><p class=\"note\">No student record is changed and no grade is finalized. Try an ambiguous packet to see the orchestration agent escalate the evidence for a teacher.</p><button onclick=\"run('ambiguous')\">Run ambiguous packet</button><button onclick=\"run('clear')\">Run clear packet</button><pre id=\"output\">Awaiting a synthetic packet.</pre></div>
<div class=\"card\"><h2>Why this is agentic</h2><p>Intake validates a packet, specialists make bounded evidence checks, and the orchestrator selects the next action. Teacher feedback closes the loop instead of being bypassed.</p></div>
<script>async function run(scenario){const output=document.getElementById('output');output.textContent='Running intake → specialists → orchestrator…';const response=await fetch('/api/demo-job',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scenario})});output.textContent=JSON.stringify(await response.json(),null,2)}const scenario=new URLSearchParams(window.location.search).get('scenario');if(scenario==='ambiguous'||scenario==='clear'){run(scenario)}</script>
</body></html>"""

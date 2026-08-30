from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.assessment import AssessmentPacket
from app.jobs import AssessmentJob, AssessmentJobStore

app = FastAPI(title="RubricOps", version="0.1.0")


class DemoRequest(BaseModel):
    scenario: str


class TeacherDecisionRequest(BaseModel):
    decision: Literal["approve_evidence", "request_reextraction"]
    note: str = ""


job_store = AssessmentJobStore()


def serialize_job(job: AssessmentJob) -> dict:
    return {
        "id": job.id,
        "status": job.status,
        "next_action": job.next_action,
        "finalized": job.finalized,
        "teacher_decision": job.teacher_decision,
        "events": [{"actor": event.actor, "reason": event.reason} for event in job.events],
    }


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
    return serialize_job(job_store.create(demo_packet(request.scenario)))


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = job_store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return serialize_job(job)


@app.post("/api/jobs/{job_id}/teacher-decision")
def record_teacher_decision(job_id: str, request: TeacherDecisionRequest) -> dict:
    job = job_store.record_teacher_decision(job_id, request.decision, request.note)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return serialize_job(job)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return """<!doctype html>
<html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">
<title>RubricOps | Teacher-supervised assessment operations</title>
<style>body{font-family:system-ui,sans-serif;background:#07131f;color:#edf6ff;max-width:850px;margin:0 auto;padding:44px 24px}h1{font-size:3rem;margin-bottom:8px}.eyebrow{color:#85d6c7;text-transform:uppercase;letter-spacing:.1em}.card{background:#102537;border:1px solid #214459;border-radius:16px;padding:24px;margin-top:24px}button{background:#85d6c7;color:#07131f;border:0;border-radius:8px;font-weight:700;padding:12px 16px;margin-right:8px;cursor:pointer}pre{white-space:pre-wrap;background:#061019;padding:18px;border-radius:10px;min-height:110px}.note{color:#b9cad8}</style></head>
<body><p class=\"eyebrow\">All Things Agentic Hackathon · synthetic demo</p><h1>RubricOps</h1><p>Specialist agents turn ambiguous assessment packets into teacher-approved next actions.</p>
<div class=\"card\"><h2>Show the decision boundary</h2><p class=\"note\">No student record is changed and no grade is finalized. Try an ambiguous packet to see the orchestration agent escalate the evidence for a teacher.</p><button onclick=\"run('ambiguous')\">Run ambiguous packet</button><button onclick=\"run('clear')\">Run clear packet</button><span id=\"review-actions\" hidden><button onclick=\"recordDecision('request_reextraction')\">Request re-extraction</button><button onclick=\"recordDecision('approve_evidence')\">Approve evidence</button></span><pre id=\"output\">Awaiting a synthetic packet.</pre></div>
<div class=\"card\"><h2>Why this is agentic</h2><p>Intake validates a packet, specialists make bounded evidence checks, and the orchestrator selects the next action. Teacher feedback closes the loop instead of being bypassed.</p></div>
<script>let currentJobId=null;async function run(scenario){const output=document.getElementById('output');output.textContent='Running intake → specialists → orchestrator…';const response=await fetch('/api/demo-job',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scenario})});const job=await response.json();currentJobId=job.id;document.getElementById('review-actions').hidden=false;output.textContent=JSON.stringify(job,null,2)}async function recordDecision(decision){if(!currentJobId)return;const response=await fetch(`/api/jobs/${currentJobId}/teacher-decision`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({decision,note:'Teacher decision recorded in synthetic demo.'})});document.getElementById('output').textContent=JSON.stringify(await response.json(),null,2);document.getElementById('review-actions').hidden=true}const scenario=new URLSearchParams(window.location.search).get('scenario');if(scenario==='ambiguous'||scenario==='clear'){run(scenario)}</script>
</body></html>"""

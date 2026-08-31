"""Private-facing case API and synthetic browser demo for RubricOps."""

from dataclasses import dataclass
from functools import lru_cache
import logging
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.assessment import AssessmentPacket
from app.auth import AuthenticationError, GoogleOidcTeacherAuthenticator, TeacherPrincipal
from app.cloud import GoogleCloudStoragePacketStore, GooglePubSubCasePublisher
from app.config import Settings
from app.domain import AssessmentCase, FollowUpTask
from app.jobs import AssessmentJob, AssessmentJobStore
from app.repository import CaseRepository, CaseStateError, FirestoreCaseRepository, InMemoryCaseRepository
from app.services import CaseIntakeService, CaseWorkerService, DispatchError, TeacherDecisionService

app = FastAPI(title="RubricOps", version="0.2.0")
teacher_bearer = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)


class CaseRequest(BaseModel):
    fixture_id: Literal["ambiguous", "clear"]

    def packet(self) -> AssessmentPacket:
        return demo_packet(self.fixture_id)


class DemoRequest(BaseModel):
    scenario: str


class TeacherDecisionRequest(BaseModel):
    decision: Literal["approve_evidence", "request_reextraction"]
    note: str = Field(min_length=1, max_length=500)


@dataclass(frozen=True)
class CaseRuntime:
    repository: CaseRepository
    teacher_decisions: TeacherDecisionService
    intake: CaseIntakeService | None = None
    worker: CaseWorkerService | None = None


def get_teacher_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(teacher_bearer),
    teacher_authorization: Annotated[str | None, Header(alias="X-Teacher-Authorization")] = None,
) -> TeacherPrincipal:
    teacher_token = credentials.credentials if credentials is not None else None
    if teacher_authorization is not None:
        scheme, separator, header_token = teacher_authorization.partition(" ")
        if scheme.lower() != "bearer" or not separator or not header_token:
            raise HTTPException(status_code=401, detail="teacher identity token must use Bearer authentication")
        teacher_token = header_token
    if teacher_token is None:
        raise HTTPException(status_code=401, detail="teacher identity token is required")
    settings = Settings.from_env()
    teacher_audience = settings.teacher_audience or settings.api_audience
    if not teacher_audience:
        raise HTTPException(status_code=503, detail="teacher identity verification is not configured")
    try:
        return GoogleOidcTeacherAuthenticator().authenticate(teacher_token, teacher_audience)
    except AuthenticationError as error:
        raise HTTPException(status_code=401, detail="teacher identity token is invalid") from error


class DemoPacketStore:
    """Local synthetic-only packet store for the reproducible browser path."""

    def __init__(self) -> None:
        self._packets: dict[str, AssessmentPacket] = {}

    def write_packet(self, case_id: str, packet: AssessmentPacket) -> str:
        packet_uri = f"gs://local-synthetic-packets/cases/{case_id}/input.json"
        self._packets[packet_uri] = packet
        return packet_uri

    def read_packet(self, packet_uri: str) -> AssessmentPacket:
        return self._packets[packet_uri]


class DemoCasePublisher:
    """Records local dispatch while the demo worker runs in the same process."""

    def publish(self, case_id: str) -> str:
        return f"local-dispatch-{case_id}"


@lru_cache
def get_cloud_runtime() -> CaseRuntime:
    settings = Settings.from_env()
    repository = FirestoreCaseRepository(settings.project_id, settings.firestore_database)
    intake = CaseIntakeService(
        repository,
        GoogleCloudStoragePacketStore(settings.packet_bucket),
        GooglePubSubCasePublisher(settings.project_id, settings.triage_topic),
    )
    return CaseRuntime(
        repository=repository,
        intake=intake,
        teacher_decisions=TeacherDecisionService(repository),
    )


@lru_cache
def get_demo_runtime() -> CaseRuntime:
    repository = InMemoryCaseRepository()
    packet_store = DemoPacketStore()
    intake = CaseIntakeService(repository, packet_store, DemoCasePublisher())
    worker = CaseWorkerService(
        repository,
        packet_store,
        triage_runner=lambda _: "local synthetic triage",
        completion_event_type="synthetic_triage_completed",
        completion_summary="Local in-memory synthetic specialist simulation completed",
    )
    return CaseRuntime(
        repository=repository,
        intake=intake,
        worker=worker,
        teacher_decisions=TeacherDecisionService(repository),
    )


def serialize_case(case: AssessmentCase, repository: CaseRepository) -> dict[str, object]:
    events, tasks = repository.get_timeline(case.case_id)
    return {
        "case_id": case.case_id,
        "packet_uri": case.packet_uri,
        "status": case.status,
        "next_action": case.next_action,
        "finalized": case.finalized,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
        "events": [event.to_document() for event in events],
        "open_tasks": [task.to_document() for task in tasks if task.status == "OPEN"],
    }


def serialize_follow_up_task(task: FollowUpTask) -> dict[str, object]:
    return task.to_document()


def require_assigned_case(
    case_id: str,
    repository: CaseRepository,
    teacher: TeacherPrincipal,
) -> AssessmentCase:
    case = repository.get_case(case_id)
    if case is None or case.authorized_teacher_subject != teacher.subject:
        raise HTTPException(status_code=404, detail="case not found")
    return case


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


def create_demo_case(scenario: str) -> dict[str, object]:
    runtime = get_demo_runtime()
    if runtime.intake is None or runtime.worker is None:
        raise RuntimeError("local demo runtime is incomplete")
    queued_case = runtime.intake.intake(demo_packet(scenario))
    completed_case = runtime.worker.process(queued_case.case_id)
    return serialize_case(completed_case, runtime.repository)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/cases")
def create_case(
    request: CaseRequest,
    runtime: CaseRuntime = Depends(get_cloud_runtime),
    teacher: TeacherPrincipal = Depends(get_teacher_principal),
) -> dict[str, object]:
    if runtime.intake is None:
        raise HTTPException(status_code=503, detail="case intake is unavailable")
    try:
        case = runtime.intake.intake(request.packet(), teacher.subject)
    except DispatchError as error:
        raise HTTPException(
            status_code=503,
            detail={"message": "case dispatch is pending retry", "case_id": error.case_id},
        ) from error
    except Exception as error:
        logger.exception("RubricOps intake failure")
        raise HTTPException(status_code=503, detail="case dispatch failed") from error
    return serialize_case(case, runtime.repository)


@app.post("/api/cases/{case_id}/dispatch")
def retry_case_dispatch(
    case_id: str,
    runtime: CaseRuntime = Depends(get_cloud_runtime),
    teacher: TeacherPrincipal = Depends(get_teacher_principal),
) -> dict[str, object]:
    require_assigned_case(case_id, runtime.repository, teacher)
    if runtime.intake is None:
        raise HTTPException(status_code=503, detail="case intake is unavailable")
    try:
        case = runtime.intake.retry_dispatch(case_id)
    except CaseStateError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except DispatchError as error:
        raise HTTPException(
            status_code=503,
            detail={"message": "case dispatch is pending retry", "case_id": error.case_id},
        ) from error
    return serialize_case(case, runtime.repository)


@app.post("/api/demo-cases/{scenario}")
def create_synthetic_demo_case(scenario: str) -> dict[str, object]:
    return create_demo_case(scenario)


@app.get("/api/cases/{case_id}")
def get_case(
    case_id: str,
    runtime: CaseRuntime = Depends(get_cloud_runtime),
    teacher: TeacherPrincipal = Depends(get_teacher_principal),
) -> dict[str, object]:
    case = require_assigned_case(case_id, runtime.repository, teacher)
    return serialize_case(case, runtime.repository)


@app.get("/api/cases/{case_id}/timeline")
def get_case_timeline(
    case_id: str,
    runtime: CaseRuntime = Depends(get_cloud_runtime),
    teacher: TeacherPrincipal = Depends(get_teacher_principal),
) -> dict[str, object]:
    case = require_assigned_case(case_id, runtime.repository, teacher)
    return serialize_case(case, runtime.repository)


@app.post("/api/cases/{case_id}/teacher-decisions")
def record_teacher_decision(
    case_id: str,
    request: TeacherDecisionRequest,
    runtime: CaseRuntime = Depends(get_cloud_runtime),
    teacher: TeacherPrincipal = Depends(get_teacher_principal),
) -> dict[str, object]:
    try:
        require_assigned_case(case_id, runtime.repository, teacher)
        case, task = runtime.teacher_decisions.decide(
            case_id,
            request.decision,
            request.note,
            teacher_subject=teacher.subject,
        )
    except CaseStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    response = serialize_case(case, runtime.repository)
    response["follow_up_task"] = serialize_follow_up_task(task)
    return response


@app.post("/api/demo-cases/{case_id}/teacher-decisions")
def record_demo_teacher_decision(
    case_id: str,
    request: TeacherDecisionRequest,
) -> dict[str, object]:
    runtime = get_demo_runtime()
    try:
        case, task = runtime.teacher_decisions.decide(
            case_id,
            request.decision,
            request.note,
            teacher_subject="synthetic-teacher",
        )
    except CaseStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    response = serialize_case(case, runtime.repository)
    response["follow_up_task"] = serialize_follow_up_task(task)
    return response


job_store = AssessmentJobStore()


def serialize_job(job: AssessmentJob) -> dict[str, object]:
    return {
        "id": job.id,
        "status": job.status,
        "next_action": job.next_action,
        "finalized": job.finalized,
        "teacher_decision": job.teacher_decision,
        "events": [{"actor": event.actor, "reason": event.reason} for event in job.events],
    }


@app.post("/api/demo-job")
def create_demo_job(request: DemoRequest) -> dict[str, object]:
    """Compatibility endpoint retained while the new Cloud demo is deployed."""
    raise HTTPException(
        status_code=410,
        detail="Use /api/demo-cases/ambiguous for the durable case workflow",
    )


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>RubricOps | Evidence-led assessment operations</title>
  <style>
    :root {
      color-scheme: dark;
      --ink: #eaf5f5;
      --muted: #99b3b7;
      --canvas: #061516;
      --surface: #0d2426;
      --surface-raised: #123136;
      --line: #245056;
      --mint: #87e8c3;
      --mint-deep: #163b36;
      --amber: #ffd07a;
      --danger: #ff9f9f;
      --radius: 18px;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-width: 320px;
      color: var(--ink);
      background: radial-gradient(circle at 88% -8%, #1b4d49 0, transparent 34rem), var(--canvas);
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    button, textarea { font: inherit; }
    button { cursor: pointer; }
    button:disabled { cursor: not-allowed; opacity: .45; }
    .shell { width: min(1180px, calc(100% - 40px)); margin: 0 auto; padding: 28px 0 52px; }
    .topbar { display: flex; align-items: center; justify-content: space-between; gap: 20px; }
    .wordmark { font-weight: 800; letter-spacing: -.04em; font-size: 1.35rem; }
    .wordmark span { color: var(--mint); }
    .environment {
      border: 1px solid #38665e;
      color: var(--mint);
      padding: 7px 10px;
      border-radius: 999px;
      text-transform: uppercase;
      font-size: .72rem;
      font-weight: 800;
      letter-spacing: .08em;
    }
    .hero { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(240px, .7fr); gap: 28px; margin: 54px 0 32px; }
    .eyebrow { color: var(--mint); font-size: .76rem; font-weight: 800; letter-spacing: .12em; text-transform: uppercase; }
    h1 { font-size: clamp(2.65rem, 6vw, 4.8rem); letter-spacing: -.07em; line-height: .94; margin: 12px 0 18px; max-width: 760px; }
    h1 em { color: var(--mint); font-style: normal; }
    .lede { color: var(--muted); font-size: 1.1rem; line-height: 1.65; max-width: 680px; margin: 0; }
    .proof-card, .panel { border: 1px solid var(--line); border-radius: var(--radius); background: rgba(13, 36, 38, .86); }
    .proof-card { padding: 22px; align-self: end; }
    .proof-card p { color: var(--muted); line-height: 1.55; margin: 10px 0 0; }
    .proof-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; margin-top: 20px; }
    .proof-grid div { background: #0a1d1f; border-radius: 10px; padding: 10px; }
    .proof-grid strong { display: block; color: var(--mint); font-size: .84rem; }
    .proof-grid small { color: var(--muted); font-size: .72rem; }
    .workflow { display: grid; grid-template-columns: minmax(280px, .8fr) minmax(0, 1.2fr); gap: 18px; }
    .panel { padding: 22px; }
    .panel-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; margin-bottom: 18px; }
    h2, h3, p { margin-top: 0; }
    h2 { font-size: 1.1rem; letter-spacing: -.02em; margin-bottom: 5px; }
    h3 { font-size: .94rem; margin-bottom: 8px; }
    .subtle { color: var(--muted); font-size: .88rem; line-height: 1.45; margin-bottom: 0; }
    .step { color: var(--mint); font-size: .74rem; font-weight: 800; letter-spacing: .1em; text-transform: uppercase; }
    .choice { display: grid; gap: 10px; margin-top: 18px; }
    .scenario { text-align: left; color: var(--ink); background: #0a1e20; border: 1px solid #285157; border-radius: 13px; padding: 15px; }
    .scenario:hover, .scenario:focus-visible { border-color: var(--mint); outline: none; background: #0e2b2d; }
    .scenario strong { display: block; font-size: .92rem; margin-bottom: 4px; }
    .scenario small { color: var(--muted); line-height: 1.4; }
    .safety { border-top: 1px solid var(--line); color: var(--muted); font-size: .78rem; line-height: 1.5; margin-top: 22px; padding-top: 16px; }
    .safety b { color: var(--amber); }
    .case-summary { display: grid; grid-template-columns: 1fr auto; gap: 12px; align-items: start; background: #0a1d1f; border: 1px solid #1e454a; border-radius: 14px; padding: 16px; }
    .case-label { color: var(--muted); font-size: .74rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
    .case-id { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .76rem; overflow-wrap: anywhere; margin-top: 5px; }
    .status { border: 1px solid #44665d; border-radius: 999px; color: var(--mint); font-size: .72rem; font-weight: 800; padding: 7px 9px; text-align: center; }
    .status.pending { border-color: #6f5d36; color: var(--amber); }
    .trace { display: grid; gap: 0; margin: 20px 0; }
    .trace-item { display: grid; grid-template-columns: 12px 1fr; gap: 12px; min-height: 53px; }
    .trace-item:not(:last-child) .rail { border-left: 1px solid #315a5c; }
    .dot { display: block; width: 10px; height: 10px; border-radius: 50%; background: #396166; margin-top: 4px; margin-left: -5px; }
    .trace-item.complete .dot { background: var(--mint); box-shadow: 0 0 0 4px rgba(135, 232, 195, .12); }
    .trace-item strong { display: block; font-size: .84rem; }
    .trace-item span { color: var(--muted); display: block; font-size: .78rem; line-height: 1.4; margin-top: 3px; }
    .empty-trace { color: var(--muted); font-size: .88rem; line-height: 1.55; margin: 20px 0; }
    .decision { border-top: 1px solid var(--line); padding-top: 19px; }
    .decision-controls { display: grid; grid-template-columns: 1fr auto auto; gap: 8px; margin-top: 11px; }
    textarea { min-height: 44px; resize: vertical; color: var(--ink); background: #07191a; border: 1px solid #315b5e; border-radius: 9px; padding: 11px; }
    textarea:focus { border-color: var(--mint); outline: 2px solid rgba(135,232,195,.16); }
    .action { border: 0; border-radius: 9px; color: #06201b; background: var(--mint); font-size: .82rem; font-weight: 800; padding: 0 12px; }
    .action.secondary { color: var(--ink); background: var(--mint-deep); border: 1px solid #38675f; }
    .next-task { display: none; margin-top: 14px; padding: 13px; color: #baf7de; background: #0d2a26; border: 1px solid #397664; border-radius: 10px; font-size: .85rem; line-height: 1.4; }
    .next-task.visible { display: block; }
    .notice { min-height: 22px; color: var(--muted); font-size: .82rem; margin: 12px 0 0; }
    .notice.error { color: var(--danger); }
    .footer-note { color: var(--muted); font-size: .78rem; line-height: 1.55; margin: 18px 2px 0; }
    @media (max-width: 760px) {
      .shell { width: min(100% - 28px, 1180px); padding-top: 18px; }
      .hero, .workflow { grid-template-columns: 1fr; }
      .hero { margin-top: 34px; }
      .decision-controls { grid-template-columns: 1fr 1fr; }
      .decision-controls textarea { grid-column: 1 / -1; }
    }
  </style>
</head>
<body>
  <main class="shell">
    <header class="topbar">
      <div class="wordmark">Rubric<span>Ops</span></div>
      <div class="environment">Local in-memory simulation</div>
    </header>
    <section class="hero">
      <div>
        <div class="eyebrow">Teacher-supervised assessment operations</div>
        <h1>Make evidence <em>actionable</em>, not automatic.</h1>
        <p class="lede">RubricOps turns uncertain assessment evidence into a visible review case, exposes the specialist trace, and gives the teacher the final decision with a concrete next task.</p>
      </div>
      <aside class="proof-card" aria-label="Deployed architecture, not exercised by this screen">
        <strong>Deployed architecture</strong>
        <p>Cloud proof is captured separately. These services are not exercised by this screen.</p>
        <div class="proof-grid">
          <div><strong>Storage</strong><small>live packet retention</small></div>
          <div><strong>Pub/Sub</strong><small>live work dispatch</small></div>
          <div><strong>Firestore</strong><small>live audit retention</small></div>
          <div><strong>Vertex</strong><small>live specialist execution</small></div>
        </div>
      </aside>
    </section>
    <section class="workflow" aria-label="Interactive synthetic workflow">
      <section class="panel">
        <div class="panel-header">
          <div><div class="step">01 · local walkthrough</div><h2>Choose a synthetic packet</h2><p class="subtle">This screen runs a local simulation of the same bounded case shape used by the cloud path.</p></div>
        </div>
        <div class="choice">
          <button class="scenario" type="button" data-scenario="ambiguous">
            <strong>Ambiguous extraction · 47% confidence</strong>
            <small>A questionable equals sign needs a teacher-directed re-extraction.</small>
          </button>
          <button class="scenario" type="button" data-scenario="clear">
            <strong>Clear evidence · 98% confidence</strong>
            <small>A teacher can approve the evidence and begin rubric review.</small>
          </button>
        </div>
        <p class="safety"><b>Decision boundary:</b> this demo never finalizes a grade or changes a learner record.</p>
      </section>
      <section class="panel" aria-live="polite">
        <div class="panel-header">
          <div><div class="step">02–04 · trace and decide</div><h2>Case control room</h2><p class="subtle">Watch the local synthetic trace, then close the loop as the teacher.</p></div>
        </div>
        <div class="case-summary">
          <div><div class="case-label">Current case</div><div class="case-id" id="case-id">No case started</div></div>
          <div class="status pending" id="case-status">Ready</div>
        </div>
        <h3 style="margin-top:20px">Specialist trace</h3>
        <div class="trace" id="trace"><p class="empty-trace">Start a synthetic case to show the local intake, specialist assessment, and teacher follow-up sequence.</p></div>
        <section class="decision">
          <div class="step">Teacher decision</div>
          <h3>Set the next task</h3>
          <p class="subtle">Your note becomes a bounded audit event; the workflow remains non-finalizing.</p>
          <div class="decision-controls">
            <textarea id="teacher-note" maxlength="500" disabled aria-label="Teacher note">The evidence needs a second look.</textarea>
            <button class="action secondary" id="reextract" type="button" disabled>Re-extract</button>
            <button class="action" id="approve" type="button" disabled>Approve evidence</button>
          </div>
          <div class="next-task" id="next-task" role="status"></div>
          <p class="notice" id="notice">The demo is ready.</p>
        </section>
      </section>
    </section>
    <p class="footer-note">Synthetic fixtures only. This screen runs an in-memory local simulation; Cloud Run, Cloud Storage, Pub/Sub, Firestore, and Vertex AI are not exercised by this screen. It never accepts student data.</p>
  </main>
  <script>
    const state = { caseId: null, case: null };
    const trace = document.querySelector('#trace');
    const caseId = document.querySelector('#case-id');
    const caseStatus = document.querySelector('#case-status');
    const teacherNote = document.querySelector('#teacher-note');
    const nextTask = document.querySelector('#next-task');
    const notice = document.querySelector('#notice');
    const decisionButtons = [document.querySelector('#reextract'), document.querySelector('#approve')];

    function escapeHtml(value) {
      return String(value).replace(/[&<>'"]/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[character]));
    }

    function setNotice(message, isError = false) {
      notice.textContent = message;
      notice.classList.toggle('error', isError);
    }

    function setDecisionEnabled(enabled) {
      teacherNote.disabled = !enabled;
      decisionButtons.forEach(button => { button.disabled = !enabled; });
    }

    function renderTrace(events) {
      trace.innerHTML = events.map(event => `
        <div class="trace-item complete">
          <div class="rail"><span class="dot"></span></div>
          <div><strong>${escapeHtml(event.actor.replaceAll('_', ' '))}</strong><span>${escapeHtml(event.summary)}</span></div>
        </div>`).join('');
    }

    function renderCase(caseData) {
      state.case = caseData;
      state.caseId = caseData.case_id;
      caseId.textContent = caseData.case_id;
      caseStatus.textContent = caseData.status.replaceAll('_', ' ');
      caseStatus.classList.remove('pending');
      renderTrace(caseData.events);
      setDecisionEnabled(caseData.status.startsWith('AWAITING_TEACHER'));
    }

    async function request(url, options) {
      const response = await fetch(url, options);
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail?.message || body.detail || 'The workflow could not complete this request.');
      return body;
    }

    async function startCase(scenario) {
      nextTask.classList.remove('visible');
      setDecisionEnabled(false);
      caseStatus.textContent = 'Running';
      caseStatus.classList.add('pending');
      trace.innerHTML = '<p class="empty-trace">Running the local synthetic case simulation…</p>';
      setNotice('Local synthetic walkthrough is running.');
      try {
        const caseData = await request(`/api/demo-cases/${scenario}`, { method: 'POST' });
        renderCase(caseData);
        teacherNote.value = scenario === 'ambiguous' ? 'The equals sign is unclear. Please re-extract this packet.' : 'The evidence is clear enough to begin rubric review.';
        setNotice('Case is ready for a teacher decision.');
      } catch (error) {
        caseStatus.textContent = 'Error';
        caseStatus.classList.add('pending');
        trace.innerHTML = '<p class="empty-trace">The trace could not be loaded.</p>';
        setNotice(error.message, true);
      }
    }

    async function submitDecision(decision) {
      if (!state.caseId) return;
      const note = teacherNote.value.trim();
      if (!note) {
        setNotice('Enter a short teacher note before choosing the next task.', true);
        teacherNote.focus();
        return;
      }
      setDecisionEnabled(false);
      setNotice('Recording the teacher decision and creating the next task.');
      try {
        const caseData = await request(`/api/demo-cases/${state.caseId}/teacher-decisions`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ decision, note })
        });
        renderCase(caseData);
        const task = caseData.follow_up_task;
        nextTask.textContent = `Follow-up task: ${task.task_type.replaceAll('_', ' ')} · ${task.summary}`;
        nextTask.classList.add('visible');
        setNotice('Teacher decision recorded. The case remains non-finalizing.');
      } catch (error) {
        setDecisionEnabled(true);
        setNotice(error.message, true);
      }
    }

    document.querySelectorAll('[data-scenario]').forEach(button => {
      button.addEventListener('click', () => startCase(button.dataset.scenario));
    });
    document.querySelector('#reextract').addEventListener('click', () => submitDecision('request_reextraction'));
    document.querySelector('#approve').addEventListener('click', () => submitDecision('approve_evidence'));
  </script>
</body>
</html>"""

"""Private-facing case API and synthetic browser demo for RubricOps."""

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException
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
) -> TeacherPrincipal:
    if credentials is None:
        raise HTTPException(status_code=401, detail="teacher identity token is required")
    settings = Settings.from_env()
    if not settings.api_audience:
        raise HTTPException(status_code=503, detail="teacher identity verification is not configured")
    try:
        return GoogleOidcTeacherAuthenticator().authenticate(credentials.credentials, settings.api_audience)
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
    worker = CaseWorkerService(repository, packet_store, triage_runner=lambda _: "local synthetic triage")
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
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RubricOps | Teacher-supervised assessment operations</title>
<style>body{font-family:system-ui,sans-serif;background:#07131f;color:#edf6ff;max-width:850px;margin:0 auto;padding:44px 24px}h1{font-size:3rem;margin-bottom:8px}.eyebrow{color:#85d6c7;text-transform:uppercase;letter-spacing:.1em}.card{background:#102537;border:1px solid #214459;border-radius:16px;padding:24px;margin-top:24px}button{background:#85d6c7;color:#07131f;border:0;border-radius:8px;font-weight:700;padding:12px 16px;margin-right:8px;cursor:pointer}pre{white-space:pre-wrap;background:#061019;padding:18px;border-radius:10px;min-height:110px}.note{color:#b9cad8}</style></head>
<body><p class="eyebrow">All Things Agentic Hackathon · synthetic demo</p><h1>RubricOps</h1><p>Specialists turn ambiguous assessment packets into teacher-approved next actions.</p>
<div class="card"><h2>Show the decision boundary</h2><p class="note">No student record is changed and no grade is finalized. The deployed workflow stores each synthetic packet, dispatches its case ID, and records a teacher decision with the next task.</p><pre id="output">The private Cloud Run API exposes /api/cases for synthetic packet intake.</pre></div>
<div class="card"><h2>Why this is operational</h2><p>Cloud Storage retains the packet. Pub/Sub delivers the work. Firestore retains the case and audit timeline. The teacher decision creates the next task.</p></div>
</body></html>"""

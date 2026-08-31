import app.main as main_module
import pytest
from pydantic import ValidationError

from app.assessment import AssessmentPacket
from app.auth import TeacherPrincipal
from app.domain import AssessmentCase
from app.main import (
    CaseRequest,
    CaseRuntime,
    TeacherDecisionRequest,
    create_demo_case,
    get_demo_runtime,
    record_teacher_decision,
    retry_case_dispatch,
)
from app.repository import InMemoryCaseRepository
from app.services import CaseIntakeService, TeacherDecisionService


def test_teacher_decision_endpoint_returns_the_created_next_task():
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-7", "gs://demo-packets/cases/case-7/input.json"))
    assert repository.claim_for_processing("case-7") is True
    repository.complete_triage("case-7", "AWAITING_TEACHER_REVIEW", "review_extraction", [])
    runtime = CaseRuntime(repository=repository, teacher_decisions=TeacherDecisionService(repository))

    response = record_teacher_decision(
        "case-7",
        TeacherDecisionRequest(
            decision="request_reextraction",
            note="The scanned equals sign is unclear.",
        ),
        runtime,
        TeacherPrincipal(subject="synthetic-teacher", email="teacher@example.edu"),
    )

    assert response["status"] == "REEXTRACTION_REQUESTED"
    assert response["follow_up_task"]["task_type"] == "REEXTRACT_PACKET"
    assert response["follow_up_task"]["status"] == "OPEN"
    assert response["finalized"] is False


def test_cloud_intake_accepts_only_a_committed_synthetic_fixture():
    """Catches an intake contract that can send caller-supplied student text to Vertex."""

    request = CaseRequest(fixture_id="ambiguous")

    assert request.packet().extraction_confidence == 0.47
    with pytest.raises(ValidationError):
        CaseRequest(
            question="A caller supplied question",
            expected_answer="A caller supplied answer",
            student_answer="A caller supplied response",
            extraction_confidence=0.98,
        )


def test_dispatch_retry_endpoint_confirms_the_existing_pending_case():
    class Publisher:
        def publish(self, case_id: str) -> str:
            assert case_id == "case-pending"
            return "message-retry"

    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.pending_dispatch("case-pending", "gs://synthetic/case-pending/input.json"))
    intake = CaseIntakeService(repository, object(), Publisher())
    runtime = CaseRuntime(repository=repository, intake=intake, teacher_decisions=TeacherDecisionService(repository))

    response = retry_case_dispatch("case-pending", runtime)

    assert response["status"] == "QUEUED"
    assert response["next_action"] == "triage_packet"
    assert [event["event_type"] for event in response["events"]][-1] == "job_dispatched"


def test_cloud_runtime_composes_case_intake_and_teacher_decisions(monkeypatch):
    """Catches a factory that silently returns None instead of a usable runtime."""

    main_module.get_cloud_runtime.cache_clear()
    repository = InMemoryCaseRepository()
    settings = main_module.Settings(
        project_id="rubricops-test",
        packet_bucket="rubricops-test-packets",
        triage_topic="rubricops-test-triage",
    )
    monkeypatch.setattr(main_module.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(main_module, "FirestoreCaseRepository", lambda *_: repository)
    monkeypatch.setattr(main_module, "GoogleCloudStoragePacketStore", lambda *_: object())
    monkeypatch.setattr(main_module, "GooglePubSubCasePublisher", lambda *_: object())

    runtime = main_module.get_cloud_runtime()

    assert runtime.repository is repository
    assert runtime.intake is not None
    assert isinstance(runtime.teacher_decisions, TeacherDecisionService)
    main_module.get_cloud_runtime.cache_clear()


def test_synthetic_demo_case_shows_dispatch_trace_before_teacher_decision():
    get_demo_runtime.cache_clear()

    response = create_demo_case("ambiguous")

    assert response["status"] == "AWAITING_TEACHER_REVIEW"
    assert response["next_action"] == "review_extraction"
    assert response["finalized"] is False
    assert [event["event_type"] for event in response["events"]] == [
        "intake_accepted",
        "job_dispatched",
        "worker_claimed",
        "specialist_trace",
        "specialist_trace",
        "specialist_trace",
        "specialist_trace",
        "vertex_adk_completed",
    ]
    assert [event["actor"] for event in response["events"] if event["event_type"] == "specialist_trace"] == [
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
        "escalation_specialist",
        "orchestrator",
    ]

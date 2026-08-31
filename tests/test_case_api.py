import logging

import app.main as main_module
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from app.assessment import AssessmentPacket
from app.auth import TeacherPrincipal
from app.domain import AssessmentCase
from app.main import (
    CaseRequest,
    CaseRuntime,
    TeacherDecisionRequest,
    create_case,
    create_demo_case,
    get_demo_runtime,
    get_case,
    get_case_timeline,
    record_teacher_decision,
    retry_case_dispatch,
)
from app.repository import InMemoryCaseRepository
from app.services import CaseIntakeService, TeacherDecisionService


def test_teacher_principal_uses_the_dedicated_teacher_token_audience(monkeypatch):
    """Cloud Run transport and application identity may require different audiences."""

    settings = main_module.Settings(
        project_id="rubricops-test",
        packet_bucket="rubricops-test-packets",
        triage_topic="rubricops-test-triage",
        api_audience="https://rubricops-api.example.run.app",
        teacher_audience="rubricops-teacher-client.apps.googleusercontent.com",
    )
    captured: dict[str, str] = {}

    class Authenticator:
        def authenticate(self, token: str, audience: str) -> TeacherPrincipal:
            captured["token"] = token
            captured["audience"] = audience
            return TeacherPrincipal(subject="teacher-subject", email="teacher@example.edu")

    monkeypatch.setattr(main_module.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(main_module, "GoogleOidcTeacherAuthenticator", Authenticator)

    principal = main_module.get_teacher_principal(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials="teacher-token")
    )

    assert principal.subject == "teacher-subject"
    assert captured == {
        "token": "teacher-token",
        "audience": "rubricops-teacher-client.apps.googleusercontent.com",
    }


def test_teacher_principal_uses_the_dedicated_header_when_transport_uses_authorization(monkeypatch):
    settings = main_module.Settings(
        project_id="rubricops-test",
        packet_bucket="rubricops-test-packets",
        triage_topic="rubricops-test-triage",
        teacher_audience="rubricops-teacher-client.apps.googleusercontent.com",
    )
    captured: dict[str, str] = {}

    class Authenticator:
        def authenticate(self, token: str, audience: str) -> TeacherPrincipal:
            captured["token"] = token
            captured["audience"] = audience
            return TeacherPrincipal(subject="teacher-subject", email="teacher@example.edu")

    monkeypatch.setattr(main_module.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(main_module, "GoogleOidcTeacherAuthenticator", Authenticator)

    main_module.get_teacher_principal(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials="transport-token"),
        "Bearer teacher-token",
    )

    assert captured == {
        "token": "teacher-token",
        "audience": "rubricops-teacher-client.apps.googleusercontent.com",
    }


def test_teacher_decision_endpoint_returns_the_created_next_task():
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-7", "gs://demo-packets/cases/case-7/input.json"))
    processing_attempt_id = repository.claim_for_processing("case-7")
    assert processing_attempt_id
    repository.complete_triage("case-7", processing_attempt_id, "AWAITING_TEACHER_REVIEW", "review_extraction", [])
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

    response = retry_case_dispatch(
        "case-pending",
        runtime,
        TeacherPrincipal(subject="synthetic-teacher", email="teacher@example.edu"),
    )

    assert response["status"] == "QUEUED"
    assert response["next_action"] == "triage_packet"
    assert [event["event_type"] for event in response["events"]][-1] == "job_dispatched"


def test_cloud_case_routes_hide_an_assigned_case_from_a_different_verified_principal():
    """Catches case reads or retry-dispatches that bypass the assigned teacher identity."""

    class Publisher:
        def publish(self, case_id: str) -> str:
            raise AssertionError("an unassigned principal must not dispatch this case")

    repository = InMemoryCaseRepository()
    repository.create_case(
        AssessmentCase.pending_dispatch(
            "case-private",
            "gs://synthetic/case-private/input.json",
            authorized_teacher_subject="assigned-subject",
        )
    )
    runtime = CaseRuntime(
        repository=repository,
        intake=CaseIntakeService(repository, object(), Publisher()),
        teacher_decisions=TeacherDecisionService(repository),
    )
    different_principal = TeacherPrincipal(subject="different-subject", email="different@example.edu")

    for route in (
        lambda: get_case("case-private", runtime, different_principal),
        lambda: get_case_timeline("case-private", runtime, different_principal),
        lambda: retry_case_dispatch("case-private", runtime, different_principal),
    ):
        with pytest.raises(HTTPException) as error:
            route()
        assert error.value.status_code == 404


def test_cloud_case_is_assigned_to_the_verified_intake_principal():
    class PacketStore:
        def write_packet(self, case_id: str, packet: AssessmentPacket) -> str:
            return f"gs://synthetic/cases/{case_id}/input.json"

        def read_packet(self, packet_uri: str) -> AssessmentPacket:
            raise AssertionError("intake does not read a packet")

    class Publisher:
        def publish(self, case_id: str) -> str:
            return "message-intake"

    repository = InMemoryCaseRepository()
    runtime = CaseRuntime(
        repository=repository,
        intake=CaseIntakeService(repository, PacketStore(), Publisher(), case_id_factory=lambda: "case-owned"),
        teacher_decisions=TeacherDecisionService(repository),
    )
    principal = TeacherPrincipal(subject="verified-subject", email="teacher@example.edu")

    response = create_case(CaseRequest(fixture_id="ambiguous"), runtime, principal)

    assert response["status"] == "QUEUED"
    assert repository.get_case("case-owned").authorized_teacher_subject == "verified-subject"


def test_cloud_intake_logs_an_internal_failure_without_exposing_it_to_the_teacher(caplog):
    class FailingIntake:
        def intake(self, *_: object) -> AssessmentCase:
            raise RuntimeError("synthetic storage adapter failure")

    runtime = CaseRuntime(
        repository=InMemoryCaseRepository(),
        intake=FailingIntake(),  # type: ignore[arg-type]
        teacher_decisions=TeacherDecisionService(InMemoryCaseRepository()),
    )
    caplog.set_level(logging.ERROR, logger="app.main")

    with pytest.raises(HTTPException) as error:
        create_case(
            CaseRequest(fixture_id="ambiguous"),
            runtime,
            TeacherPrincipal(subject="teacher", email="teacher@example.edu"),
        )

    assert error.value.status_code == 503
    assert error.value.detail == "case dispatch failed"
    assert "RubricOps intake failure" in caplog.text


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
        "synthetic_triage_completed",
    ]
    assert [event["actor"] for event in response["events"] if event["event_type"] == "specialist_trace"] == [
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
        "escalation_specialist",
        "orchestrator",
    ]


def test_synthetic_demo_does_not_claim_vertex_or_durable_cloud_execution():
    """Catches local demo evidence that is labelled as a deployed cloud operation."""

    get_demo_runtime.cache_clear()

    response = create_demo_case("ambiguous")

    completion = response["events"][-1]
    assert completion["event_type"] == "synthetic_triage_completed"
    assert "Vertex" not in completion["summary"]


def test_browser_homepage_exposes_the_full_synthetic_case_walkthrough():
    """Catches a landing page that cannot demonstrate intake, trace, and teacher follow-up."""

    page = main_module.index()

    assert 'data-scenario="ambiguous"' in page
    assert 'data-scenario="clear"' in page
    assert "Specialist trace" in page
    assert "Teacher decision" in page
    assert "Follow-up task" in page
    assert "/api/demo-cases/" in page


def test_browser_homepage_labels_the_walkthrough_as_a_local_simulation():
    """Catches cloud proof language on a screen that only exercises the in-memory demo runtime."""

    page = main_module.index()

    assert "Local in-memory simulation" in page
    assert "not exercised by this screen" in page

import os

import pytest
from fastapi import HTTPException

from app.assessment import AssessmentPacket, run_assessment_job
from app.agent import build_triage_agent
from app.adk_runtime import configure_vertex_runtime, prompt_for_packet
from app.config import Settings

from app.main import DemoRequest, create_demo_job


def test_routes_ambiguous_evidence_to_teacher_queue():
    packet = AssessmentPacket(
        question="Solve 3x + 4 = 19.",
        expected_answer="x = 5",
        student_answer="x = 5, because 3x = 15",
        extraction_confidence=0.47,
    )

    result = run_assessment_job(packet)

    assert result.status == "needs_teacher_review"
    assert result.next_action == "review_extraction"
    assert [event.actor for event in result.events] == [
        "intake",
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
        "escalation_specialist",
        "orchestrator",
    ]
    assert "below 0.80" in result.events[1].reason
    assert "teacher approval" in result.events[2].reason
    assert "teacher review" in result.events[3].reason
    assert result.events[-1].actor == "orchestrator"
    assert "low extraction confidence" in result.events[-1].reason


def test_auto_ready_packet_still_requires_teacher_approval():
    packet = AssessmentPacket(
        question="Solve 3x + 4 = 19.",
        expected_answer="x = 5",
        student_answer="x = 5",
        extraction_confidence=0.98,
    )

    result = run_assessment_job(packet)

    assert result.status == "ready_for_teacher_approval"
    assert result.next_action == "approve_or_correct"
    assert [event.actor for event in result.events] == [
        "intake",
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
        "escalation_specialist",
        "orchestrator",
    ]
    assert "meets 0.80" in result.events[1].reason
    assert "teacher evidence approval" in result.events[3].reason
    assert result.finalized is False


def test_legacy_demo_job_endpoint_directs_callers_to_the_durable_case_flow():
    with pytest.raises(HTTPException) as error:
        create_demo_job(DemoRequest(scenario="ambiguous"))

    assert error.value.status_code == 410
    assert error.value.detail == "Use /api/demo-cases/ambiguous for the durable case workflow"


def test_triage_agent_is_a_bounded_google_adk_agent():
    agent = build_triage_agent()

    assert agent.name == "assessment_triage"
    assert agent.model == "gemini-3.7-flash"
    assert "never finalize" in agent.instruction.lower()
    assert {specialist.name for specialist in agent.sub_agents} == {
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
        "escalation_specialist",
    }
    assert all("teacher" in specialist.instruction.lower() for specialist in agent.sub_agents)


def test_live_adk_prompt_is_bounded_to_the_supplied_synthetic_packet():
    packet = AssessmentPacket(
        question="Solve 3x + 4 = 19.",
        expected_answer="x = 5",
        student_answer="x = 5, because 3x = 15",
        extraction_confidence=0.47,
    )

    prompt = prompt_for_packet(packet)

    assert "Synthetic assessment packet" in prompt
    assert "Solve 3x + 4 = 19." in prompt
    assert "0.47" in prompt
    assert "Never finalize a grade" in prompt


def test_vertex_runtime_uses_the_isolated_project_model_and_global_endpoint(monkeypatch):
    monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    settings = Settings(
        project_id="neuraconcept-rubricops-2026",
        packet_bucket="rubricops-packets",
        triage_topic="rubricops-case-intake",
    )

    configure_vertex_runtime(settings)

    assert os.environ["GOOGLE_GENAI_USE_VERTEXAI"] == "TRUE"
    assert os.environ["GOOGLE_CLOUD_PROJECT"] == "neuraconcept-rubricops-2026"
    assert os.environ["GOOGLE_CLOUD_LOCATION"] == "global"

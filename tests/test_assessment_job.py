from app.assessment import AssessmentPacket, run_assessment_job
from app.agent import build_triage_agent
from app.adk_runtime import prompt_for_packet
from fastapi.testclient import TestClient

from app.main import app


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
        "orchestrator",
    ]
    assert "below 0.80" in result.events[1].reason
    assert "teacher approval" in result.events[2].reason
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
        "orchestrator",
    ]
    assert "meets 0.80" in result.events[1].reason
    assert result.finalized is False


def test_demo_job_endpoint_returns_traceable_teacher_queue():
    client = TestClient(app)

    response = client.post("/api/demo-job", json={"scenario": "ambiguous"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_teacher_review"
    assert body["next_action"] == "review_extraction"
    assert body["events"][-1]["actor"] == "orchestrator"


def test_triage_agent_is_a_bounded_google_adk_agent():
    agent = build_triage_agent()

    assert agent.name == "assessment_triage"
    assert agent.model == "gemini-3.5-flash"
    assert "never finalize" in agent.instruction.lower()
    assert {specialist.name for specialist in agent.sub_agents} == {
        "evidence_quality_specialist",
        "rubric_alignment_specialist",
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

from app.domain import AssessmentCase, FollowUpTask, TeacherDecision
from app.repository import InMemoryCaseRepository


def seeded_case_repository() -> InMemoryCaseRepository:
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-1", "gs://packets/case-1/input.json"))
    return repository


def test_claim_is_idempotent_and_second_delivery_does_not_duplicate_trace():
    repository = seeded_case_repository()

    assert repository.claim_for_processing("case-1") is True
    assert repository.claim_for_processing("case-1") is False
    assert repository.get_case("case-1").status == "PROCESSING"


def test_record_decision_writes_event_and_follow_up_task_without_finalizing():
    repository = seeded_case_repository()
    assert repository.claim_for_processing("case-1") is True
    repository.complete_triage("case-1", "AWAITING_TEACHER_REVIEW", "review_extraction", [])
    task = FollowUpTask.new("case-1", "REEXTRACT_PACKET", "Teacher requested re-extraction")

    updated = repository.record_decision(
        "case-1",
        TeacherDecision.create("request_reextraction", "Equals sign is unclear."),
        task,
    )

    events, tasks = repository.get_timeline("case-1")
    assert updated.status == "REEXTRACTION_REQUESTED"
    assert updated.next_action == "reextract_packet"
    assert updated.finalized is False
    assert events[-2].actor == "teacher:synthetic-teacher"
    assert events[-2].event_type == "teacher_decision_recorded"
    assert "Equals sign is unclear" in events[-2].summary
    assert events[-1].event_type == "follow_up_task_created"
    assert tasks == [task]

import pytest

from app.domain import AssessmentCase, FollowUpTask, TeacherDecision
from app.repository import CaseStateError, InMemoryCaseRepository


def seeded_case_repository() -> InMemoryCaseRepository:
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-1", "gs://packets/case-1/input.json"))
    return repository


def test_claim_is_idempotent_and_second_delivery_does_not_duplicate_trace():
    repository = seeded_case_repository()

    assert repository.claim_for_processing("case-1")
    assert repository.claim_for_processing("case-1") is None
    assert repository.get_case("case-1").status == "PROCESSING"


def test_reclaimed_processing_lease_cannot_complete_with_the_stale_attempt():
    """Catches a late worker overwriting the result of the worker that reclaimed its lease."""

    observed_time = "2026-08-31T00:00:00Z"
    repository = InMemoryCaseRepository(clock=lambda: observed_time)
    repository.create_case(AssessmentCase.new("case-lease", "gs://packets/case-lease/input.json"))

    original_attempt = repository.claim_for_processing("case-lease")
    observed_time = "2026-08-31T00:02:01Z"
    reclaimed_attempt = repository.claim_for_processing("case-lease")

    assert original_attempt
    assert reclaimed_attempt
    assert reclaimed_attempt != original_attempt

    with pytest.raises(CaseStateError, match="processing lease"):
        repository.complete_triage(
            "case-lease",
            original_attempt,
            "AWAITING_TEACHER_REVIEW",
            "review_extraction",
            [],
        )

    completed = repository.complete_triage(
        "case-lease",
        reclaimed_attempt,
        "AWAITING_TEACHER_APPROVAL",
        "approve_or_correct",
        [],
    )

    assert completed.status == "AWAITING_TEACHER_APPROVAL"


def test_record_decision_writes_event_and_follow_up_task_without_finalizing():
    repository = seeded_case_repository()
    processing_attempt_id = repository.claim_for_processing("case-1")
    assert processing_attempt_id
    repository.complete_triage(
        "case-1",
        processing_attempt_id,
        "AWAITING_TEACHER_REVIEW",
        "review_extraction",
        [],
    )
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

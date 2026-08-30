from app.assessment import AssessmentPacket
from app.jobs import AssessmentJobStore


def test_teacher_decision_is_recorded_without_finalizing_a_grade():
    store = AssessmentJobStore()
    job = store.create(
        AssessmentPacket(
            question="Solve 3x + 4 = 19.",
            expected_answer="x = 5",
            student_answer="x = 5, because 3x = 15",
            extraction_confidence=0.47,
        )
    )

    updated = store.record_teacher_decision(
        job.id,
        decision="request_reextraction",
        note="The scanned equals sign is unclear.",
    )

    assert updated.status == "teacher_decision_recorded"
    assert updated.finalized is False
    assert updated.teacher_decision == "request_reextraction"
    assert updated.events[-1].actor == "teacher"
    assert "equals sign is unclear" in updated.events[-1].reason


def test_unknown_job_has_no_teacher_decision_to_record():
    store = AssessmentJobStore()

    assert store.record_teacher_decision("missing", "approve", "") is None

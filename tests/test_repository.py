import pytest

from app.domain import AssessmentCase, AuditEvent, FollowUpTask, TeacherDecision
from app.repository import CaseStateError, FirestoreCaseRepository, InMemoryCaseRepository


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


def test_firestore_transitions_run_inside_an_active_transaction(monkeypatch):
    """Catches an adapter that reads from a Firestore transaction before it begins."""

    class Snapshot:
        exists = True

        def __init__(self, document: dict[str, object]) -> None:
            self._document = document

        def to_dict(self) -> dict[str, object]:
            return self._document

    class ChildReference:
        pass

    class Collection:
        def document(self, _: str) -> ChildReference:
            return ChildReference()

    class Reference:
        def __init__(self, document: dict[str, object]) -> None:
            self._document = document

        def get(self, *, transaction: object) -> Snapshot:
            if not getattr(transaction, "in_progress", False):
                raise ValueError("Transaction not in progress")
            return Snapshot(self._document)

        def collection(self, _: str) -> Collection:
            return Collection()

    class Transaction:
        def __init__(self) -> None:
            self.in_progress = False
            self.writes: list[tuple[object, dict[str, object]]] = []
            self.committed = False

        def set(self, reference: object, document: dict[str, object]) -> None:
            self.writes.append((reference, document))

        def commit(self) -> None:
            self.committed = True

    class Cases:
        def __init__(self, reference: Reference) -> None:
            self._reference = reference

        def document(self, _: str) -> Reference:
            return self._reference

    class Client:
        def __init__(self, document: dict[str, object]) -> None:
            self.reference = Reference(document)
            self.transaction_instance = Transaction()

        def collection(self, _: str) -> Cases:
            return Cases(self.reference)

        def transaction(self) -> Transaction:
            return self.transaction_instance

    existing = AssessmentCase.pending_dispatch("case-firestore", "gs://packets/case-firestore/input.json")
    client = Client(existing.to_document())
    repository = FirestoreCaseRepository("rubricops-test", client=client)

    def run_transaction(operation):
        transaction = client.transaction()
        transaction.in_progress = True
        result = operation(transaction)
        transaction.commit()
        return result

    monkeypatch.setattr(repository, "_run_transaction", run_transaction, raising=False)

    updated = repository.append_events(
        "case-firestore",
        [AuditEvent.create("case-firestore", "intake_accepted", "intake", "Stored a synthetic packet")],
    )
    attempt_id = repository.claim_for_processing("case-firestore")

    assert updated.status == "PUBLISH_PENDING"
    assert attempt_id
    assert client.transaction_instance.committed is True
    assert len(client.transaction_instance.writes) == 3

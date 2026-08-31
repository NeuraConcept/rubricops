import pytest

from app.assessment import AssessmentPacket
from app.domain import AssessmentCase
from app.repository import InMemoryCaseRepository
from app.services import (
    CaseIntakeService,
    CaseWorkerService,
    DispatchError,
    TeacherAuthorizationError,
    TeacherDecisionService,
)


def ambiguous_packet() -> AssessmentPacket:
    return AssessmentPacket(
        question="Solve 3x + 4 = 19.",
        expected_answer="x = 5",
        student_answer="x = 5, because 3x = 15",
        extraction_confidence=0.47,
    )


class FakePacketStore:
    def __init__(self) -> None:
        self.uris: list[str] = []
        self.packets: dict[str, AssessmentPacket] = {}

    def write_packet(self, case_id: str, packet: AssessmentPacket) -> str:
        uri = f"gs://demo-packets/cases/{case_id}/input.json"
        self.uris.append(uri)
        self.packets[uri] = packet
        return uri

    def read_packet(self, packet_uri: str) -> AssessmentPacket:
        return self.packets[packet_uri]


class FakeCasePublisher:
    def __init__(self) -> None:
        self.case_ids: list[str] = []

    def publish(self, case_id: str) -> str:
        self.case_ids.append(case_id)
        return "message-1"


class FailingPublisher:
    def publish(self, case_id: str) -> str:
        raise RuntimeError("Pub/Sub is unavailable")


class FailOncePublisher:
    def __init__(self) -> None:
        self.case_ids: list[str] = []

    def publish(self, case_id: str) -> str:
        self.case_ids.append(case_id)
        if len(self.case_ids) == 1:
            raise RuntimeError("Pub/Sub response timed out")
        return "message-2"


def test_intake_stores_packet_creates_case_and_publishes_case_id():
    repository = InMemoryCaseRepository()
    packets = FakePacketStore()
    publisher = FakeCasePublisher()
    service = CaseIntakeService(repository, packets, publisher, case_id_factory=lambda: "case-1")

    case = service.intake(ambiguous_packet())

    assert case.status == "QUEUED"
    assert case.packet_uri == "gs://demo-packets/cases/case-1/input.json"
    assert packets.uris == [case.packet_uri]
    assert publisher.case_ids == [case.case_id]
    events, _ = repository.get_timeline(case.case_id)
    assert [event.event_type for event in events] == ["intake_accepted", "job_dispatched"]
    assert all("Solve" not in event.summary for event in events)


def test_publish_failure_keeps_a_case_in_the_durable_dispatch_outbox():
    repository = InMemoryCaseRepository()
    service = CaseIntakeService(
        repository,
        FakePacketStore(),
        FailingPublisher(),
        case_id_factory=lambda: "case-2",
    )

    with pytest.raises(DispatchError, match="case-2"):
        service.intake(ambiguous_packet())

    case = repository.get_case("case-2")
    events, _ = repository.get_timeline("case-2")
    assert case.status == "PUBLISH_PENDING"
    assert case.next_action == "retry_dispatch"
    assert events[-1].event_type == "dispatch_unconfirmed"


def test_retry_dispatch_confirms_a_pending_outbox_case_without_creating_another_case():
    repository = InMemoryCaseRepository()
    publisher = FailOncePublisher()
    service = CaseIntakeService(
        repository,
        FakePacketStore(),
        publisher,
        case_id_factory=lambda: "case-retry-dispatch",
    )

    with pytest.raises(DispatchError):
        service.intake(ambiguous_packet())

    queued = service.retry_dispatch("case-retry-dispatch")

    events, _ = repository.get_timeline("case-retry-dispatch")
    assert queued.status == "QUEUED"
    assert queued.next_action == "triage_packet"
    assert publisher.case_ids == ["case-retry-dispatch", "case-retry-dispatch"]
    assert [event.event_type for event in events] == [
        "intake_accepted",
        "dispatch_unconfirmed",
        "job_dispatched",
    ]


def test_dispatch_retry_sweep_publishes_each_pending_outbox_case_once():
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.pending_dispatch("case-outbox-1", "gs://synthetic/case-outbox-1/input.json"))
    repository.create_case(AssessmentCase.pending_dispatch("case-outbox-2", "gs://synthetic/case-outbox-2/input.json"))
    publisher = FakeCasePublisher()
    service = CaseIntakeService(repository, FakePacketStore(), publisher)

    confirmed_case_ids = service.retry_pending_dispatches()

    assert confirmed_case_ids == ["case-outbox-1", "case-outbox-2"]
    assert publisher.case_ids == ["case-outbox-1", "case-outbox-2"]
    assert repository.get_case("case-outbox-1").status == "QUEUED"
    assert repository.get_case("case-outbox-2").status == "QUEUED"


def test_worker_completes_ambiguous_case_with_safe_escalation():
    repository = InMemoryCaseRepository()
    packets = FakePacketStore()
    packet_uri = packets.write_packet("case-3", ambiguous_packet())
    repository.create_case(AssessmentCase.new("case-3", packet_uri))
    service = CaseWorkerService(repository, packets, triage_runner=lambda _: "triage complete")

    updated = service.process("case-3")

    events, _ = repository.get_timeline("case-3")
    assert updated.status == "AWAITING_TEACHER_REVIEW"
    assert updated.next_action == "review_extraction"
    assert updated.finalized is False
    assert "escalation_specialist" in [event.actor for event in events]
    assert events[-1].event_type == "vertex_adk_completed"


def test_worker_ignores_a_duplicate_delivery_after_case_completion():
    repository = InMemoryCaseRepository()
    packets = FakePacketStore()
    packet_uri = packets.write_packet("case-4", ambiguous_packet())
    repository.create_case(AssessmentCase.new("case-4", packet_uri))
    calls: list[str] = []
    service = CaseWorkerService(
        repository,
        packets,
        triage_runner=lambda _: calls.append("called") or "triage complete",
    )

    service.process("case-4")
    repeated = service.process("case-4")

    assert repeated.status == "AWAITING_TEACHER_REVIEW"
    assert calls == ["called"]


def test_worker_rejects_a_second_delivery_while_the_case_is_actively_leased():
    """Catches a concurrent delivery that would be acknowledged while work is in flight."""

    repository = InMemoryCaseRepository()
    packets = FakePacketStore()
    packet_uri = packets.write_packet("case-lease", ambiguous_packet())
    repository.create_case(AssessmentCase.new("case-lease", packet_uri))
    assert repository.claim_for_processing("case-lease")
    service = CaseWorkerService(repository, packets, triage_runner=lambda _: "triage complete")

    with pytest.raises(Exception) as active_lease_error:
        service.process("case-lease")
    assert type(active_lease_error.value).__name__ == "CaseInProgressError"


def test_worker_reclaims_a_case_after_its_processing_lease_expires():
    """Catches a crash-after-claim state that a later Pub/Sub delivery cannot recover."""

    observed_time = "2026-08-31T00:00:00Z"
    repository = InMemoryCaseRepository(clock=lambda: observed_time)
    packets = FakePacketStore()
    packet_uri = packets.write_packet("case-expired-lease", ambiguous_packet())
    repository.create_case(AssessmentCase.new("case-expired-lease", packet_uri))
    assert repository.claim_for_processing("case-expired-lease")
    service = CaseWorkerService(repository, packets, triage_runner=lambda _: "triage complete")

    observed_time = "2026-08-31T00:02:01Z"
    completed = service.process("case-expired-lease")

    events, _ = repository.get_timeline("case-expired-lease")
    assert completed.status == "AWAITING_TEACHER_REVIEW"
    assert [event.event_type for event in events].count("processing_lease_reclaimed") == 1


def test_worker_requeues_a_case_when_vertex_triage_has_a_transient_failure():
    """Catches a worker failure that leaves a Pub/Sub redelivery stuck in PROCESSING."""

    repository = InMemoryCaseRepository()
    packets = FakePacketStore()
    packet_uri = packets.write_packet("case-retry", ambiguous_packet())
    repository.create_case(AssessmentCase.new("case-retry", packet_uri))
    outcomes = [RuntimeError("Vertex temporarily unavailable"), "triage complete"]

    def triage_runner(_: AssessmentPacket) -> str:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    service = CaseWorkerService(repository, packets, triage_runner=triage_runner)

    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        service.process("case-retry")

    released = repository.get_case("case-retry")
    assert released is not None
    assert released.status == "QUEUED"
    assert released.next_action == "triage_packet"

    completed = service.process("case-retry")

    events, _ = repository.get_timeline("case-retry")
    assert completed.status == "AWAITING_TEACHER_REVIEW"
    assert [event.event_type for event in events].count("worker_retry_scheduled") == 1
    assert [event.event_type for event in events].count("vertex_adk_completed") == 1


def test_reextraction_decision_creates_a_durable_follow_up_task():
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-5", "gs://demo-packets/cases/case-5/input.json"))
    processing_attempt_id = repository.claim_for_processing("case-5")
    assert processing_attempt_id
    repository.complete_triage(
        "case-5",
        processing_attempt_id,
        "AWAITING_TEACHER_REVIEW",
        "review_extraction",
        [],
    )

    case, task = TeacherDecisionService(repository).decide(
        "case-5",
        "request_reextraction",
        "The scanned equals sign is unclear.",
        teacher_subject="synthetic-teacher",
    )

    events, tasks = repository.get_timeline("case-5")
    assert case.status == "REEXTRACTION_REQUESTED"
    assert case.finalized is False
    assert task.task_type == "REEXTRACT_PACKET"
    assert task.status == "OPEN"
    assert tasks == [task]
    assert [event.event_type for event in events[-2:]] == [
        "teacher_decision_recorded",
        "follow_up_task_created",
    ]
    assert events[-2].actor == "teacher:synthetic-teacher"


def test_evidence_approval_creates_a_rubric_review_task():
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-6", "gs://demo-packets/cases/case-6/input.json"))
    processing_attempt_id = repository.claim_for_processing("case-6")
    assert processing_attempt_id
    repository.complete_triage(
        "case-6",
        processing_attempt_id,
        "AWAITING_TEACHER_APPROVAL",
        "approve_or_correct",
        [],
    )

    case, task = TeacherDecisionService(repository).decide(
        "case-6",
        "approve_evidence",
        "Source packet checked.",
    )

    assert case.status == "EVIDENCE_APPROVED"
    assert case.finalized is False
    assert task.task_type == "BEGIN_RUBRIC_REVIEW"


def test_teacher_cannot_decide_a_case_assigned_to_a_different_principal():
    repository = InMemoryCaseRepository()
    repository.create_case(AssessmentCase.new("case-private", "gs://synthetic/case-private/input.json"))
    processing_attempt_id = repository.claim_for_processing("case-private")
    assert processing_attempt_id
    repository.complete_triage(
        "case-private",
        processing_attempt_id,
        "AWAITING_TEACHER_REVIEW",
        "review_extraction",
        [],
    )

    with pytest.raises(TeacherAuthorizationError, match="not authorized"):
        TeacherDecisionService(repository).decide(
            "case-private",
            "request_reextraction",
            "The scan is unclear.",
            teacher_subject="another-subject",
        )

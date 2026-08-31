"""Application services that connect RubricOps' storage, queue, and case state."""

from collections.abc import Callable
from uuid import uuid4

from app.assessment import AssessmentPacket, run_assessment_job
from app.cloud import CasePublisher, PacketStore
from app.domain import AssessmentCase, AuditEvent, FollowUpTask, TeacherDecision
from app.repository import CaseRepository, CaseStateError


class DispatchError(RuntimeError):
    """Raised after a stored case could not be published to its worker topic."""


class CaseIntakeService:
    """Stores a packet, creates durable state, then sends a minimal async message."""

    def __init__(
        self,
        repository: CaseRepository,
        packet_store: PacketStore,
        publisher: CasePublisher,
        case_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.repository = repository
        self._packet_store = packet_store
        self._publisher = publisher
        self._case_id_factory = case_id_factory or (lambda: str(uuid4()))
        self.last_case_id: str | None = None

    def intake(self, packet: AssessmentPacket) -> AssessmentCase:
        case_id = self._case_id_factory()
        self.last_case_id = case_id
        packet_uri = self._packet_store.write_packet(case_id, packet)
        case = self.repository.create_case(AssessmentCase.new(case_id, packet_uri))
        self.repository.append_events(
            case_id,
            [
                AuditEvent.create(
                    case_id,
                    "intake_accepted",
                    "intake",
                    "Stored synthetic packet and created a durable case",
                )
            ],
        )
        try:
            message_id = self._publisher.publish(case_id)
        except Exception as error:
            self.repository.mark_dispatch_failed(case_id)
            raise DispatchError(f"Unable to dispatch case {case_id}") from error
        self.repository.append_events(
            case_id,
            [
                AuditEvent.create(
                    case_id,
                    "job_dispatched",
                    "intake",
                    f"Published case dispatch message {message_id}",
                )
            ],
        )
        return self.repository.get_case(case.case_id) or case


class CaseWorkerService:
    """Claims a queued case, runs bounded triage, and stores a safe event trace."""

    def __init__(
        self,
        repository: CaseRepository,
        packet_store: PacketStore,
        triage_runner: Callable[[AssessmentPacket], str],
    ) -> None:
        self._repository = repository
        self._packet_store = packet_store
        self._triage_runner = triage_runner

    def process(self, case_id: str) -> AssessmentCase:
        case = self._repository.get_case(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        if not self._repository.claim_for_processing(case_id):
            return case
        self._repository.append_events(
            case_id,
            [
                AuditEvent.create(
                    case_id,
                    "worker_claimed",
                    "worker",
                    "Cloud Run worker claimed the queued case",
                )
            ],
        )
        try:
            packet = self._packet_store.read_packet(case.packet_uri)
            self._triage_runner(packet)
        except Exception:
            self._repository.release_for_retry(case_id)
            raise
        result = run_assessment_job(packet)
        status = (
            "AWAITING_TEACHER_REVIEW"
            if result.status == "needs_teacher_review"
            else "AWAITING_TEACHER_APPROVAL"
        )
        events = [
            AuditEvent.create(case_id, "specialist_trace", event.actor, event.reason)
            for event in result.events
            if event.actor != "intake"
        ]
        events.append(
            AuditEvent.create(
                case_id,
                "vertex_adk_completed",
                "assessment_triage",
                "Vertex ADK specialist run completed",
            )
        )
        return self._repository.complete_triage(case_id, status, result.next_action, events)


class TeacherDecisionService:
    """Converts a teacher's bounded decision into the workflow's next durable task."""

    _DECISION_TASKS = {
        "request_reextraction": (
            "REEXTRACT_PACKET",
            "Re-extract the synthetic assessment packet under teacher direction",
        ),
        "approve_evidence": (
            "BEGIN_RUBRIC_REVIEW",
            "Begin teacher-approved rubric review for the synthetic packet",
        ),
    }

    def __init__(self, repository: CaseRepository) -> None:
        self._repository = repository

    def decide(self, case_id: str, decision: str, note: str) -> tuple[AssessmentCase, FollowUpTask]:
        if decision not in self._DECISION_TASKS:
            raise ValueError("decision must be request_reextraction or approve_evidence")
        normalized_note = note.strip()
        if not normalized_note:
            raise ValueError("teacher note is required")
        if len(normalized_note) > 500:
            raise ValueError("teacher note must contain at most 500 characters")
        task_type, summary = self._DECISION_TASKS[decision]
        teacher_decision = TeacherDecision.create(decision, normalized_note)
        task = FollowUpTask.new(case_id, task_type, summary)
        case = self._repository.record_decision(case_id, teacher_decision, task)
        return case, task

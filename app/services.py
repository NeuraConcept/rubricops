"""Application services that connect RubricOps' storage, queue, and case state."""

from collections.abc import Callable
from uuid import uuid4

from app.assessment import AssessmentPacket, run_assessment_job
from app.cloud import CasePublisher, PacketStore
from app.domain import AssessmentCase, AuditEvent, FollowUpTask, TeacherDecision
from app.repository import CaseLeaseLostError, CaseRepository, CaseStateError


class DispatchError(RuntimeError):
    """Raised after a stored case could not be published to its worker topic."""

    def __init__(self, case_id: str) -> None:
        super().__init__(f"Unable to confirm dispatch for case {case_id}")
        self.case_id = case_id


class CaseInProgressError(RuntimeError):
    """Raised so Pub/Sub redelivers instead of acknowledging an active case lease."""


class TeacherAuthorizationError(CaseStateError):
    """Raised when a principal is not assigned to the synthetic case."""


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

    def intake(self, packet: AssessmentPacket, teacher_subject: str = "synthetic-teacher") -> AssessmentCase:
        case_id = self._case_id_factory()
        self.last_case_id = case_id
        packet_uri = self._packet_store.write_packet(case_id, packet)
        case = self.repository.create_case(
            AssessmentCase.pending_dispatch(case_id, packet_uri, authorized_teacher_subject=teacher_subject)
        )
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
        return self.retry_dispatch(case.case_id)

    def retry_dispatch(self, case_id: str) -> AssessmentCase:
        case = self.repository.get_case(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        if case.status != "PUBLISH_PENDING":
            return case
        try:
            message_id = self._publisher.publish(case_id)
        except Exception as error:
            self.repository.append_events(
                case_id,
                [
                    AuditEvent.create(
                        case_id,
                        "dispatch_unconfirmed",
                        "intake",
                        "Pub/Sub dispatch was not confirmed; case remains available for retry",
                    )
                ],
            )
            raise DispatchError(case_id) from error
        return self.repository.confirm_dispatch(case_id, message_id)

    def retry_pending_dispatches(self, limit: int = 50) -> list[str]:
        confirmed_case_ids: list[str] = []
        for case in self.repository.list_pending_dispatches(limit):
            try:
                self.retry_dispatch(case.case_id)
            except DispatchError:
                continue
            confirmed_case_ids.append(case.case_id)
        return confirmed_case_ids


class CaseWorkerService:
    """Claims a queued case, runs bounded triage, and stores a safe event trace."""

    def __init__(
        self,
        repository: CaseRepository,
        packet_store: PacketStore,
        triage_runner: Callable[[AssessmentPacket], str],
        completion_event_type: str = "vertex_adk_completed",
        completion_summary: str = "Vertex ADK specialist run completed",
    ) -> None:
        self._repository = repository
        self._packet_store = packet_store
        self._triage_runner = triage_runner
        self._completion_event_type = completion_event_type
        self._completion_summary = completion_summary

    def process(self, case_id: str) -> AssessmentCase:
        case = self._repository.get_case(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        processing_attempt_id = self._repository.claim_for_processing(case_id)
        if processing_attempt_id is None:
            current_case = self._repository.get_case(case_id)
            if current_case is not None and current_case.status == "PROCESSING":
                raise CaseInProgressError(f"case {case_id} is actively leased for processing")
            return current_case or case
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
            processing_attempt_id=processing_attempt_id,
        )
        try:
            packet = self._packet_store.read_packet(case.packet_uri)
            self._triage_runner(packet)
        except Exception:
            try:
                self._repository.release_for_retry(case_id, processing_attempt_id)
            except CaseLeaseLostError:
                current_case = self._repository.get_case(case_id)
                if current_case is not None:
                    return current_case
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
                self._completion_event_type,
                "assessment_triage",
                self._completion_summary,
            )
        )
        try:
            return self._repository.complete_triage(
                case_id,
                processing_attempt_id,
                status,
                result.next_action,
                events,
            )
        except CaseLeaseLostError:
            current_case = self._repository.get_case(case_id)
            if current_case is not None:
                return current_case
            raise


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

    def decide(
        self,
        case_id: str,
        decision: str,
        note: str,
        teacher_subject: str = "synthetic-teacher",
    ) -> tuple[AssessmentCase, FollowUpTask]:
        if decision not in self._DECISION_TASKS:
            raise ValueError("decision must be request_reextraction or approve_evidence")
        normalized_note = note.strip()
        if not normalized_note:
            raise ValueError("teacher note is required")
        if len(normalized_note) > 500:
            raise ValueError("teacher note must contain at most 500 characters")
        case = self._repository.get_case(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        if case.authorized_teacher_subject != teacher_subject:
            raise TeacherAuthorizationError(f"teacher is not authorized for case {case_id}")
        task_type, summary = self._DECISION_TASKS[decision]
        teacher_decision = TeacherDecision.create(decision, normalized_note, teacher_subject)
        task = FollowUpTask.new(case_id, task_type, summary)
        case = self._repository.record_decision(case_id, teacher_decision, task)
        return case, task

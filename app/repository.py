"""Case persistence abstractions for RubricOps' synthetic assessment workflow."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any, Callable, Protocol
from uuid import uuid4

from app.domain import AssessmentCase, AuditEvent, FollowUpTask, TeacherDecision, utc_now


class CaseStateError(ValueError):
    """Raised when an operation does not match the current case state."""


class CaseLeaseLostError(CaseStateError):
    """Raised when a worker tries to write after another delivery reclaimed its lease."""


class CaseRepository(Protocol):
    def create_case(self, case: AssessmentCase) -> AssessmentCase: ...

    def get_case(self, case_id: str) -> AssessmentCase | None: ...

    def list_pending_dispatches(self, limit: int = 50) -> list[AssessmentCase]: ...

    def append_events(
        self,
        case_id: str,
        events: list[AuditEvent],
        *,
        processing_attempt_id: str | None = None,
    ) -> AssessmentCase: ...

    def confirm_dispatch(self, case_id: str, message_id: str) -> AssessmentCase: ...

    def claim_for_processing(self, case_id: str) -> str | None: ...

    def release_for_retry(self, case_id: str, processing_attempt_id: str) -> AssessmentCase: ...

    def complete_triage(
        self,
        case_id: str,
        processing_attempt_id: str,
        status: str,
        next_action: str,
        events: list[AuditEvent],
    ) -> AssessmentCase: ...

    def mark_dispatch_failed(self, case_id: str) -> AssessmentCase: ...

    def record_decision(
        self,
        case_id: str,
        decision: TeacherDecision,
        task: FollowUpTask,
    ) -> AssessmentCase: ...

    def get_timeline(self, case_id: str) -> tuple[list[AuditEvent], list[FollowUpTask]]: ...


class InMemoryCaseRepository:
    """Thread-safe fake persistence used by local tests and the no-cloud demo."""

    _LEASE_SECONDS = 120

    def __init__(self, clock: Callable[[], str] = utc_now) -> None:
        self._cases: dict[str, AssessmentCase] = {}
        self._events: dict[str, list[AuditEvent]] = {}
        self._tasks: dict[str, list[FollowUpTask]] = {}
        self._lock = Lock()
        self._clock = clock

    def create_case(self, case: AssessmentCase) -> AssessmentCase:
        with self._lock:
            if case.case_id in self._cases:
                raise CaseStateError(f"case already exists: {case.case_id}")
            self._cases[case.case_id] = case
            self._events[case.case_id] = []
            self._tasks[case.case_id] = []
            return case

    def get_case(self, case_id: str) -> AssessmentCase | None:
        with self._lock:
            return self._cases.get(case_id)

    def list_pending_dispatches(self, limit: int = 50) -> list[AssessmentCase]:
        with self._lock:
            pending = [case for case in self._cases.values() if case.status == "PUBLISH_PENDING"]
            return sorted(pending, key=lambda case: (case.created_at, case.case_id))[:limit]

    def append_events(
        self,
        case_id: str,
        events: list[AuditEvent],
        *,
        processing_attempt_id: str | None = None,
    ) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status == "PROCESSING":
                self._require_active_processing_lease(case, processing_attempt_id)
            self._events[case_id].extend(events)
            return self._replace_case(case)

    def confirm_dispatch(self, case_id: str, message_id: str) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status != "PUBLISH_PENDING":
                raise CaseStateError(f"case {case_id} cannot confirm dispatch from {case.status}")
            self._events[case_id].append(
                AuditEvent.create(
                    case_id,
                    "job_dispatched",
                    "intake",
                    f"Published case dispatch message {message_id}",
                )
            )
            return self._replace_case(case, status="QUEUED", next_action="triage_packet", lease_expires_at=None)

    def claim_for_processing(self, case_id: str) -> str | None:
        with self._lock:
            case = self._require_case(case_id)
            now = self._clock()
            has_expired_lease = case.status == "PROCESSING" and _lease_has_expired(case, now)
            if case.status not in {"PUBLISH_PENDING", "QUEUED"} and not has_expired_lease:
                return None
            if has_expired_lease:
                self._events[case_id].append(
                    AuditEvent.create(
                        case_id,
                        "processing_lease_reclaimed",
                        "worker",
                        "An expired worker lease was reclaimed for Pub/Sub redelivery",
                    )
                )
            processing_attempt_id = str(uuid4())
            self._replace_case(
                case,
                status="PROCESSING",
                next_action="triage_packet",
                lease_expires_at=_lease_expiry(now, self._LEASE_SECONDS),
                processing_attempt_id=processing_attempt_id,
                updated_at=now,
            )
            return processing_attempt_id

    def release_for_retry(self, case_id: str, processing_attempt_id: str) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            self._require_active_processing_lease(case, processing_attempt_id)
            self._events[case_id].append(
                AuditEvent.create(
                    case_id,
                    "worker_retry_scheduled",
                    "worker",
                    "Triage did not complete; released the case for Pub/Sub redelivery",
                )
            )
            return self._replace_case(
                case,
                status="QUEUED",
                next_action="triage_packet",
                lease_expires_at=None,
                processing_attempt_id=None,
            )

    def complete_triage(
        self,
        case_id: str,
        processing_attempt_id: str,
        status: str,
        next_action: str,
        events: list[AuditEvent],
    ) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            self._require_active_processing_lease(case, processing_attempt_id)
            self._events[case_id].extend(events)
            return self._replace_case(
                case,
                status=status,
                next_action=next_action,
                lease_expires_at=None,
                processing_attempt_id=None,
            )

    def mark_dispatch_failed(self, case_id: str) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status != "QUEUED":
                raise CaseStateError(f"case {case_id} cannot fail dispatch from {case.status}")
            self._events[case_id].append(
                AuditEvent.create(case_id, "dispatch_failed", "intake", "Pub/Sub dispatch failed; retry needed")
            )
            return self._replace_case(case, status="FAILED", next_action="retry_dispatch", lease_expires_at=None)

    def record_decision(
        self,
        case_id: str,
        decision: TeacherDecision,
        task: FollowUpTask,
    ) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status not in {"AWAITING_TEACHER_REVIEW", "AWAITING_TEACHER_APPROVAL"}:
                raise CaseStateError(f"case {case_id} is not awaiting a teacher decision")
            if decision.decision == "request_reextraction":
                status, next_action = "REEXTRACTION_REQUESTED", "reextract_packet"
            elif decision.decision == "approve_evidence":
                status, next_action = "EVIDENCE_APPROVED", "begin_rubric_review"
            else:
                raise CaseStateError(f"unsupported teacher decision: {decision.decision}")
            self._events[case_id].extend(
                [
                    AuditEvent.create(
                        case_id,
                        "teacher_decision_recorded",
                        f"teacher:{decision.teacher_subject}",
                        f"Recorded {decision.decision}: {decision.note}",
                    ),
                    AuditEvent.create(
                        case_id,
                        "follow_up_task_created",
                        "workflow",
                        f"Created {task.task_type} task {task.task_id}",
                    ),
                ]
            )
            self._tasks[case_id].append(task)
            return self._replace_case(case, status=status, next_action=next_action, lease_expires_at=None)

    def get_timeline(self, case_id: str) -> tuple[list[AuditEvent], list[FollowUpTask]]:
        with self._lock:
            self._require_case(case_id)
            return list(self._events[case_id]), list(self._tasks[case_id])

    def _require_case(self, case_id: str) -> AssessmentCase:
        case = self._cases.get(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        return case

    @staticmethod
    def _require_active_processing_lease(case: AssessmentCase, processing_attempt_id: str | None) -> None:
        if case.status != "PROCESSING":
            raise CaseStateError(f"case {case.case_id} is not processing")
        if not processing_attempt_id or case.processing_attempt_id != processing_attempt_id:
            raise CaseLeaseLostError(f"processing lease no longer belongs to this worker for case {case.case_id}")

    def _replace_case(self, case: AssessmentCase, **changes: object) -> AssessmentCase:
        changes.setdefault("updated_at", self._clock())
        updated = replace(case, finalized=False, **changes)
        self._cases[case.case_id] = updated
        return updated


class FirestoreCaseRepository:
    """Firestore implementation with transactions around state transitions."""

    def __init__(self, project_id: str, database: str = "(default)", client: Any | None = None) -> None:
        if client is None:
            from google.cloud import firestore

            client = firestore.Client(project=project_id, database=database)
        self._client = client

    def create_case(self, case: AssessmentCase) -> AssessmentCase:
        self._case_ref(case.case_id).create(case.to_document())
        return case

    def get_case(self, case_id: str) -> AssessmentCase | None:
        snapshot = self._case_ref(case_id).get()
        return AssessmentCase.from_document(snapshot.to_dict()) if snapshot.exists else None

    def list_pending_dispatches(self, limit: int = 50) -> list[AssessmentCase]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        snapshots = (
            self._client.collection("cases")
            .where(filter=FieldFilter("status", "==", "PUBLISH_PENDING"))
            .order_by("created_at")
            .limit(limit)
            .stream()
        )
        return [AssessmentCase.from_document(snapshot.to_dict()) for snapshot in snapshots]

    def append_events(
        self,
        case_id: str,
        events: list[AuditEvent],
        *,
        processing_attempt_id: str | None = None,
    ) -> AssessmentCase:
        return self._transition(
            case_id,
            {"PUBLISH_PENDING", "QUEUED", "PROCESSING", "AWAITING_TEACHER_REVIEW", "AWAITING_TEACHER_APPROVAL"},
            events=events,
            processing_attempt_id=processing_attempt_id,
        )

    def confirm_dispatch(self, case_id: str, message_id: str) -> AssessmentCase:
        event = AuditEvent.create(
            case_id,
            "job_dispatched",
            "intake",
            f"Published case dispatch message {message_id}",
        )
        return self._transition(
            case_id,
            {"PUBLISH_PENDING"},
            status="QUEUED",
            next_action="triage_packet",
            events=[event],
        )

    def claim_for_processing(self, case_id: str) -> str | None:
        reference = self._case_ref(case_id)
        processing_attempt_id = str(uuid4())

        def claim(transaction: Any) -> str | None:
            snapshot = reference.get(transaction=transaction)
            if not snapshot.exists:
                return None
            current = AssessmentCase.from_document(snapshot.to_dict())
            now = utc_now()
            has_expired_lease = current.status == "PROCESSING" and _lease_has_expired(current, now)
            if current.status not in {"PUBLISH_PENDING", "QUEUED"} and not has_expired_lease:
                return None
            updated = replace(
                current,
                status="PROCESSING",
                next_action="triage_packet",
                finalized=False,
                updated_at=now,
                lease_expires_at=_lease_expiry(now, 120),
                processing_attempt_id=processing_attempt_id,
            )
            transaction.set(reference, updated.to_document())
            if has_expired_lease:
                event = AuditEvent.create(
                    case_id,
                    "processing_lease_reclaimed",
                    "worker",
                    "An expired worker lease was reclaimed for Pub/Sub redelivery",
                )
                transaction.set(reference.collection("events").document(event.event_id), event.to_document())
            return processing_attempt_id

        return self._run_transaction(claim)

    def release_for_retry(self, case_id: str, processing_attempt_id: str) -> AssessmentCase:
        event = AuditEvent.create(
            case_id,
            "worker_retry_scheduled",
            "worker",
            "Triage did not complete; released the case for Pub/Sub redelivery",
        )
        return self._transition(
            case_id,
            {"PROCESSING"},
            status="QUEUED",
            next_action="triage_packet",
            events=[event],
            processing_attempt_id=processing_attempt_id,
        )

    def complete_triage(
        self,
        case_id: str,
        processing_attempt_id: str,
        status: str,
        next_action: str,
        events: list[AuditEvent],
    ) -> AssessmentCase:
        return self._transition(
            case_id,
            {"PROCESSING"},
            status=status,
            next_action=next_action,
            events=events,
            processing_attempt_id=processing_attempt_id,
        )

    def mark_dispatch_failed(self, case_id: str) -> AssessmentCase:
        event = AuditEvent.create(case_id, "dispatch_failed", "intake", "Pub/Sub dispatch failed; retry needed")
        return self._transition(
            case_id,
            {"QUEUED"},
            status="FAILED",
            next_action="retry_dispatch",
            events=[event],
        )

    def record_decision(
        self,
        case_id: str,
        decision: TeacherDecision,
        task: FollowUpTask,
    ) -> AssessmentCase:
        if decision.decision == "request_reextraction":
            status, next_action = "REEXTRACTION_REQUESTED", "reextract_packet"
        elif decision.decision == "approve_evidence":
            status, next_action = "EVIDENCE_APPROVED", "begin_rubric_review"
        else:
            raise CaseStateError(f"unsupported teacher decision: {decision.decision}")
        events = [
            AuditEvent.create(
                case_id,
                "teacher_decision_recorded",
                f"teacher:{decision.teacher_subject}",
                f"Recorded {decision.decision}: {decision.note}",
            ),
            AuditEvent.create(case_id, "follow_up_task_created", "workflow", f"Created {task.task_type} task {task.task_id}"),
        ]
        return self._transition(
            case_id,
            {"AWAITING_TEACHER_REVIEW", "AWAITING_TEACHER_APPROVAL"},
            status=status,
            next_action=next_action,
            events=events,
            task=task,
        )

    def get_timeline(self, case_id: str) -> tuple[list[AuditEvent], list[FollowUpTask]]:
        self._require_firestore_case(case_id)
        events = [
            AuditEvent.from_document(snapshot.to_dict())
            for snapshot in self._case_ref(case_id).collection("events").order_by("occurred_at").stream()
        ]
        tasks = [
            FollowUpTask.from_document(snapshot.to_dict())
            for snapshot in self._case_ref(case_id).collection("tasks").order_by("created_at").stream()
        ]
        return events, tasks

    def _case_ref(self, case_id: str) -> Any:
        return self._client.collection("cases").document(case_id)

    def _require_firestore_case(self, case_id: str) -> AssessmentCase:
        case = self.get_case(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        return case

    def _transition(
        self,
        case_id: str,
        allowed_statuses: set[str],
        *,
        status: str | None = None,
        next_action: str | None = None,
        events: list[AuditEvent] | None = None,
        task: FollowUpTask | None = None,
        processing_attempt_id: str | None = None,
    ) -> AssessmentCase:
        reference = self._case_ref(case_id)
        def transition(transaction: Any) -> AssessmentCase:
            snapshot = reference.get(transaction=transaction)
            if not snapshot.exists:
                raise CaseStateError(f"unknown case: {case_id}")
            current = AssessmentCase.from_document(snapshot.to_dict())
            if current.status not in allowed_statuses:
                raise CaseStateError(f"case {case_id} cannot transition from {current.status}")
            if current.status == "PROCESSING":
                InMemoryCaseRepository._require_active_processing_lease(current, processing_attempt_id)
            now = utc_now()
            resolved_status = status or current.status
            updated = replace(
                current,
                status=resolved_status,
                next_action=next_action or current.next_action,
                finalized=False,
                updated_at=now,
                lease_expires_at=(
                    _lease_expiry(now, 120)
                    if status == "PROCESSING"
                    else None
                    if status is not None
                    else current.lease_expires_at
                ),
                processing_attempt_id=current.processing_attempt_id if resolved_status == "PROCESSING" else None,
            )
            transaction.set(reference, updated.to_document())
            for event in events or []:
                transaction.set(reference.collection("events").document(event.event_id), event.to_document())
            if task is not None:
                transaction.set(reference.collection("tasks").document(task.task_id), task.to_document())
            return updated

        return self._run_transaction(transition)

    def _run_transaction(self, operation: Callable[[Any], Any]) -> Any:
        from google.cloud import firestore

        return firestore.transactional(operation)(self._client.transaction())


def _lease_expiry(now: str, seconds: int) -> str:
    timestamp = datetime.fromisoformat(now.replace("Z", "+00:00"))
    return (timestamp.astimezone(UTC) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _lease_has_expired(case: AssessmentCase, now: str) -> bool:
    return case.lease_expires_at is not None and case.lease_expires_at <= now

"""Case persistence abstractions for RubricOps' synthetic assessment workflow."""

from dataclasses import replace
from threading import Lock
from typing import Any, Protocol

from app.domain import AssessmentCase, AuditEvent, FollowUpTask, TeacherDecision, utc_now


class CaseStateError(ValueError):
    """Raised when an operation does not match the current case state."""


class CaseRepository(Protocol):
    def create_case(self, case: AssessmentCase) -> AssessmentCase: ...

    def get_case(self, case_id: str) -> AssessmentCase | None: ...

    def append_events(self, case_id: str, events: list[AuditEvent]) -> AssessmentCase: ...

    def claim_for_processing(self, case_id: str) -> bool: ...

    def release_for_retry(self, case_id: str) -> AssessmentCase: ...

    def complete_triage(
        self,
        case_id: str,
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

    def __init__(self) -> None:
        self._cases: dict[str, AssessmentCase] = {}
        self._events: dict[str, list[AuditEvent]] = {}
        self._tasks: dict[str, list[FollowUpTask]] = {}
        self._lock = Lock()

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

    def append_events(self, case_id: str, events: list[AuditEvent]) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            self._events[case_id].extend(events)
            return self._replace_case(case)

    def claim_for_processing(self, case_id: str) -> bool:
        with self._lock:
            case = self._require_case(case_id)
            if case.status != "QUEUED":
                return False
            self._replace_case(case, status="PROCESSING", next_action="triage_packet")
            return True

    def release_for_retry(self, case_id: str) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status != "PROCESSING":
                raise CaseStateError(f"case {case_id} cannot retry from {case.status}")
            self._events[case_id].append(
                AuditEvent.create(
                    case_id,
                    "worker_retry_scheduled",
                    "worker",
                    "Triage did not complete; released the case for Pub/Sub redelivery",
                )
            )
            return self._replace_case(case, status="QUEUED", next_action="triage_packet")

    def complete_triage(
        self,
        case_id: str,
        status: str,
        next_action: str,
        events: list[AuditEvent],
    ) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status != "PROCESSING":
                raise CaseStateError(f"case {case_id} is not processing")
            self._events[case_id].extend(events)
            return self._replace_case(case, status=status, next_action=next_action)

    def mark_dispatch_failed(self, case_id: str) -> AssessmentCase:
        with self._lock:
            case = self._require_case(case_id)
            if case.status != "QUEUED":
                raise CaseStateError(f"case {case_id} cannot fail dispatch from {case.status}")
            self._events[case_id].append(
                AuditEvent.create(case_id, "dispatch_failed", "intake", "Pub/Sub dispatch failed; retry needed")
            )
            return self._replace_case(case, status="FAILED", next_action="retry_dispatch")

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
                        "teacher",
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
            return self._replace_case(case, status=status, next_action=next_action)

    def get_timeline(self, case_id: str) -> tuple[list[AuditEvent], list[FollowUpTask]]:
        with self._lock:
            self._require_case(case_id)
            return list(self._events[case_id]), list(self._tasks[case_id])

    def _require_case(self, case_id: str) -> AssessmentCase:
        case = self._cases.get(case_id)
        if case is None:
            raise CaseStateError(f"unknown case: {case_id}")
        return case

    def _replace_case(self, case: AssessmentCase, **changes: object) -> AssessmentCase:
        updated = replace(case, finalized=False, updated_at=utc_now(), **changes)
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

    def append_events(self, case_id: str, events: list[AuditEvent]) -> AssessmentCase:
        return self._transition(case_id, {"QUEUED", "PROCESSING", "AWAITING_TEACHER_REVIEW", "AWAITING_TEACHER_APPROVAL"}, events=events)

    def claim_for_processing(self, case_id: str) -> bool:
        case = self.get_case(case_id)
        if case is None or case.status != "QUEUED":
            return False
        try:
            self._transition(case_id, {"QUEUED"}, status="PROCESSING", next_action="triage_packet")
        except CaseStateError:
            return False
        return True

    def release_for_retry(self, case_id: str) -> AssessmentCase:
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
        )

    def complete_triage(
        self,
        case_id: str,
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
            AuditEvent.create(case_id, "teacher_decision_recorded", "teacher", f"Recorded {decision.decision}: {decision.note}"),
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
    ) -> AssessmentCase:
        reference = self._case_ref(case_id)
        transaction = self._client.transaction()
        snapshot = reference.get(transaction=transaction)
        if not snapshot.exists:
            raise CaseStateError(f"unknown case: {case_id}")
        current = AssessmentCase.from_document(snapshot.to_dict())
        if current.status not in allowed_statuses:
            raise CaseStateError(f"case {case_id} cannot transition from {current.status}")
        updated = replace(
            current,
            status=status or current.status,
            next_action=next_action or current.next_action,
            finalized=False,
            updated_at=utc_now(),
        )
        transaction.set(reference, updated.to_document())
        for event in events or []:
            transaction.set(reference.collection("events").document(event.event_id), event.to_document())
        if task is not None:
            transaction.set(reference.collection("tasks").document(task.task_id), task.to_document())
        transaction.commit()
        return updated

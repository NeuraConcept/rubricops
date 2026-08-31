"""Durable data contracts for synthetic RubricOps assessment cases."""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from uuid import uuid4


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class AssessmentCase:
    case_id: str
    packet_uri: str
    status: str
    next_action: str
    finalized: bool
    created_at: str
    updated_at: str
    lease_expires_at: str | None
    processing_attempt_id: str | None
    authorized_teacher_subject: str

    @classmethod
    def new(
        cls,
        case_id: str,
        packet_uri: str,
        authorized_teacher_subject: str = "synthetic-teacher",
    ) -> "AssessmentCase":
        timestamp = utc_now()
        return cls(
            case_id=case_id,
            packet_uri=packet_uri,
            status="QUEUED",
            next_action="triage_packet",
            finalized=False,
            created_at=timestamp,
            updated_at=timestamp,
            lease_expires_at=None,
            processing_attempt_id=None,
            authorized_teacher_subject=authorized_teacher_subject,
        )

    @classmethod
    def pending_dispatch(
        cls,
        case_id: str,
        packet_uri: str,
        authorized_teacher_subject: str = "synthetic-teacher",
    ) -> "AssessmentCase":
        timestamp = utc_now()
        return cls(
            case_id=case_id,
            packet_uri=packet_uri,
            status="PUBLISH_PENDING",
            next_action="retry_dispatch",
            finalized=False,
            created_at=timestamp,
            updated_at=timestamp,
            lease_expires_at=None,
            processing_attempt_id=None,
            authorized_teacher_subject=authorized_teacher_subject,
        )

    def to_document(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_document(cls, document: dict[str, object]) -> "AssessmentCase":
        return cls(
            case_id=str(document["case_id"]),
            packet_uri=str(document["packet_uri"]),
            status=str(document["status"]),
            next_action=str(document["next_action"]),
            finalized=bool(document["finalized"]),
            created_at=str(document["created_at"]),
            updated_at=str(document["updated_at"]),
            lease_expires_at=str(document["lease_expires_at"]) if document.get("lease_expires_at") else None,
            processing_attempt_id=(
                str(document["processing_attempt_id"]) if document.get("processing_attempt_id") else None
            ),
            authorized_teacher_subject=str(document.get("authorized_teacher_subject", "synthetic-teacher")),
        )


@dataclass(frozen=True)
class AuditEvent:
    event_id: str
    case_id: str
    event_type: str
    actor: str
    summary: str
    occurred_at: str

    @classmethod
    def create(cls, case_id: str, event_type: str, actor: str, summary: str) -> "AuditEvent":
        return cls(
            event_id=str(uuid4()),
            case_id=case_id,
            event_type=event_type,
            actor=actor,
            summary=summary,
            occurred_at=utc_now(),
        )

    def to_document(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_document(cls, document: dict[str, object]) -> "AuditEvent":
        return cls(
            event_id=str(document["event_id"]),
            case_id=str(document["case_id"]),
            event_type=str(document["event_type"]),
            actor=str(document["actor"]),
            summary=str(document["summary"]),
            occurred_at=str(document["occurred_at"]),
        )


@dataclass(frozen=True)
class FollowUpTask:
    task_id: str
    case_id: str
    task_type: str
    summary: str
    status: str
    created_at: str

    @classmethod
    def new(cls, case_id: str, task_type: str, summary: str) -> "FollowUpTask":
        return cls(
            task_id=str(uuid4()),
            case_id=case_id,
            task_type=task_type,
            summary=summary,
            status="OPEN",
            created_at=utc_now(),
        )

    def to_document(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_document(cls, document: dict[str, object]) -> "FollowUpTask":
        return cls(
            task_id=str(document["task_id"]),
            case_id=str(document["case_id"]),
            task_type=str(document["task_type"]),
            summary=str(document["summary"]),
            status=str(document["status"]),
            created_at=str(document["created_at"]),
        )


@dataclass(frozen=True)
class TeacherDecision:
    decision: str
    note: str
    decided_at: str
    teacher_subject: str

    @classmethod
    def create(cls, decision: str, note: str, teacher_subject: str = "synthetic-teacher") -> "TeacherDecision":
        return cls(decision=decision, note=note, decided_at=utc_now(), teacher_subject=teacher_subject)

    def to_document(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_document(cls, document: dict[str, object]) -> "TeacherDecision":
        return cls(
            decision=str(document["decision"]),
            note=str(document["note"]),
            decided_at=str(document["decided_at"]),
            teacher_subject=str(document.get("teacher_subject", "synthetic-teacher")),
        )

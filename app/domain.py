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

    @classmethod
    def new(cls, case_id: str, packet_uri: str) -> "AssessmentCase":
        timestamp = utc_now()
        return cls(
            case_id=case_id,
            packet_uri=packet_uri,
            status="QUEUED",
            next_action="triage_packet",
            finalized=False,
            created_at=timestamp,
            updated_at=timestamp,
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

    @classmethod
    def create(cls, decision: str, note: str) -> "TeacherDecision":
        return cls(decision=decision, note=note, decided_at=utc_now())

    def to_document(self) -> dict[str, object]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_document(cls, document: dict[str, object]) -> "TeacherDecision":
        return cls(
            decision=str(document["decision"]),
            note=str(document["note"]),
            decided_at=str(document["decided_at"]),
        )

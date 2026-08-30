"""In-memory review queue for the synthetic RubricOps demonstration."""

from dataclasses import dataclass
from uuid import uuid4

from app.assessment import AgentEvent, AssessmentPacket, run_assessment_job


@dataclass(frozen=True)
class AssessmentJob:
    id: str
    status: str
    next_action: str
    finalized: bool
    events: list[AgentEvent]
    teacher_decision: str | None = None


class AssessmentJobStore:
    """A deliberately ephemeral queue used only with synthetic demo packets."""

    def __init__(self) -> None:
        self._jobs: dict[str, AssessmentJob] = {}

    def create(self, packet: AssessmentPacket) -> AssessmentJob:
        result = run_assessment_job(packet)
        job = AssessmentJob(
            id=str(uuid4()),
            status=result.status,
            next_action=result.next_action,
            finalized=result.finalized,
            events=result.events,
        )
        self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> AssessmentJob | None:
        return self._jobs.get(job_id)

    def record_teacher_decision(
        self,
        job_id: str,
        decision: str,
        note: str,
    ) -> AssessmentJob | None:
        job = self.get(job_id)
        if job is None:
            return None

        recorded = AssessmentJob(
            id=job.id,
            status="teacher_decision_recorded",
            next_action="none",
            finalized=False,
            events=[
                *job.events,
                AgentEvent(
                    actor="teacher",
                    reason=f"recorded {decision}: {note or 'no note supplied'}",
                ),
            ],
            teacher_decision=decision,
        )
        self._jobs[job.id] = recorded
        return recorded

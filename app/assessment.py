from dataclasses import dataclass


@dataclass(frozen=True)
class AssessmentPacket:
    question: str
    expected_answer: str
    student_answer: str
    extraction_confidence: float


@dataclass(frozen=True)
class AgentEvent:
    actor: str
    reason: str


@dataclass(frozen=True)
class AssessmentResult:
    status: str
    next_action: str
    finalized: bool
    events: list[AgentEvent]


def run_assessment_job(packet: AssessmentPacket) -> AssessmentResult:
    events = [AgentEvent(actor="intake", reason="validated synthetic assessment packet")]
    if packet.extraction_confidence < 0.8:
        events.append(
            AgentEvent(
                actor="orchestrator",
                reason="low extraction confidence; routed to teacher review",
            )
        )
        return AssessmentResult(
            status="needs_teacher_review",
            next_action="review_extraction",
            finalized=False,
            events=events,
        )

    events.append(
        AgentEvent(
            actor="orchestrator",
            reason="evidence is ready for a teacher approval decision",
        )
    )
    return AssessmentResult(
        status="ready_for_teacher_approval",
        next_action="approve_or_correct",
        finalized=False,
        events=events,
    )

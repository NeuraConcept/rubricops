"""Opt-in execution path for RubricOps' Google ADK workflow.

The ordinary browser demo is deterministic so that judges can reproduce its
safety boundary without credentials. This module provides the corresponding
Gemini-backed ADK execution path for a synthetic or explicitly authorized
packet. It is never enabled by default in the deployed demo.
"""

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent import build_triage_agent
from app.assessment import AssessmentPacket


def prompt_for_packet(packet: AssessmentPacket) -> str:
    """Build a minimal, bounded prompt from one supplied assessment packet."""
    return (
        "Synthetic assessment packet. Analyze only this supplied evidence.\n"
        f"Question: {packet.question}\n"
        f"Expected answer: {packet.expected_answer}\n"
        f"Student response: {packet.student_answer}\n"
        f"Extraction confidence: {packet.extraction_confidence:.2f}\n\n"
        "Return a short evidence assessment and one bounded next action. "
        "Never finalize a grade, alter a learner record, or infer absent facts."
    )


async def run_synthetic_triage(packet: AssessmentPacket) -> str:
    """Run the ADK orchestrator for a supplied packet and return its final response."""
    app_name = "rubricops"
    session_service = InMemorySessionService()
    runner = Runner(
        app_name=app_name,
        agent=build_triage_agent(),
        session_service=session_service,
    )
    session = await session_service.create_session(app_name=app_name, user_id="synthetic-demo")
    message = types.Content(role="user", parts=[types.Part(text=prompt_for_packet(packet))])

    final_response = ""
    async for event in runner.run_async(
        user_id=session.user_id,
        session_id=session.id,
        new_message=message,
    ):
        if event.is_final_response() and event.content and event.content.parts:
            final_response = "".join(part.text or "" for part in event.content.parts if part.text).strip()

    if not final_response:
        raise RuntimeError("The ADK triage workflow did not produce a final response")
    return final_response

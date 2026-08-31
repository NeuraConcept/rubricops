"""Opt-in execution paths for RubricOps' bounded Google ADK workflow.

The ordinary browser demo is deterministic so that judges can reproduce its
safety boundary without credentials. This module provides the corresponding
Gemini-backed ADK execution path for a synthetic or explicitly authorized
packet. It is never enabled by default in the deployed demo.
"""

import asyncio
import os

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.agent import build_triage_agent
from app.assessment import AssessmentPacket
from app.config import Settings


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


def configure_vertex_runtime(settings: Settings) -> None:
    """Select Vertex AI using application-default credentials, never an API key."""
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", settings.project_id)
    os.environ.setdefault("GOOGLE_CLOUD_LOCATION", settings.vertex_location)


async def _run_triage(packet: AssessmentPacket, model_id: str) -> str:
    app_name = "rubricops"
    session_service = InMemorySessionService()
    runner = Runner(
        app_name=app_name,
        agent=build_triage_agent(model_id),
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


async def run_synthetic_triage(packet: AssessmentPacket) -> str:
    """Run the default ADK topology for an authorized local synthetic packet."""
    return await _run_triage(packet, "gemini-3.7-flash")


async def run_vertex_triage(packet: AssessmentPacket, settings: Settings) -> str:
    """Run the ADK topology through Vertex AI application-default credentials."""
    configure_vertex_runtime(settings)
    return await _run_triage(packet, settings.model_id)


def run_vertex_triage_sync(packet: AssessmentPacket, settings: Settings) -> str:
    """Run one worker triage call from Cloud Run's synchronous request handler."""
    return asyncio.run(run_vertex_triage(packet, settings))

"""Google ADK configuration for the RubricOps triage agent.

The web demo uses deterministic synthetic fixtures so it is reproducible. This
agent is the production model boundary used when a teacher initiates a genuine
triage run; its instruction intentionally prohibits autonomous grading.
"""

from google.adk.agents import Agent


def build_triage_agent() -> Agent:
    return Agent(
        name="assessment_triage",
        model="gemini-3.5-flash",
        description="Routes incomplete or ambiguous assessment evidence to a teacher.",
        instruction=(
            "You are RubricOps' assessment triage agent. Work only with the supplied "
            "synthetic or authorized assessment evidence. Identify missing, ambiguous, "
            "or conflicting evidence and propose a bounded next action. Never finalize a "
            "grade, alter a learner record, or infer facts that are absent from the packet. "
            "When evidence is insufficient, route the case to teacher review and state why."
        ),
    )

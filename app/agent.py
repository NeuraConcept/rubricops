"""Google ADK configuration for the RubricOps triage agent.

The web demo uses deterministic synthetic fixtures so it is reproducible. This
agent is the production model boundary used when a teacher initiates a genuine
triage run; its instruction intentionally prohibits autonomous grading.
"""

from google.adk.agents import Agent


def build_triage_agent() -> Agent:
    evidence_quality_specialist = Agent(
        name="evidence_quality_specialist",
        model="gemini-3.5-flash",
        description="Checks whether extracted assessment evidence is sufficient to act on.",
        instruction=(
            "Review only the supplied assessment packet. Identify missing, ambiguous, "
            "or conflicting evidence. Recommend teacher review whenever confidence is "
            "insufficient. Never finalize a grade or modify a learner record."
        ),
    )
    rubric_alignment_specialist = Agent(
        name="rubric_alignment_specialist",
        model="gemini-3.5-flash",
        description="Checks whether the supplied expected answer supports a bounded next action.",
        instruction=(
            "Review only the question, expected answer, and submitted response supplied "
            "in the packet. Flag absent or conflicting rubric evidence for teacher review. "
            "Never finalize a grade or modify a learner record."
        ),
    )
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
        sub_agents=[evidence_quality_specialist, rubric_alignment_specialist],
    )

"""Runtime configuration for the isolated RubricOps cloud workflow."""

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    """Cloud resource names and the bounded Vertex model selection."""

    project_id: str
    packet_bucket: str
    triage_topic: str
    firestore_database: str = "(default)"
    vertex_location: str = "global"
    model_id: str = "gemini-3.7-flash"
    api_audience: str | None = None
    teacher_audience: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        required = (
            "GOOGLE_CLOUD_PROJECT",
            "RUBRICOPS_PACKET_BUCKET",
            "RUBRICOPS_TRIAGE_TOPIC",
        )
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            raise RuntimeError(f"Missing required RubricOps settings: {', '.join(missing)}")
        return cls(
            project_id=os.environ["GOOGLE_CLOUD_PROJECT"],
            packet_bucket=os.environ["RUBRICOPS_PACKET_BUCKET"],
            triage_topic=os.environ["RUBRICOPS_TRIAGE_TOPIC"],
            firestore_database=os.environ.get("RUBRICOPS_FIRESTORE_DATABASE", "(default)"),
            vertex_location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
            model_id=os.environ.get("RUBRICOPS_MODEL_ID", "gemini-3.7-flash"),
            api_audience=os.environ.get("RUBRICOPS_API_AUDIENCE"),
            teacher_audience=os.environ.get("RUBRICOPS_TEACHER_AUDIENCE"),
        )

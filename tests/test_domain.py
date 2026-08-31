from app.config import Settings
from app.domain import AssessmentCase


def test_settings_default_to_vertex_gemini_37_and_global_location(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-project")
    monkeypatch.setenv("RUBRICOPS_PACKET_BUCKET", "demo-packets")
    monkeypatch.setenv("RUBRICOPS_TRIAGE_TOPIC", "case-intake")

    settings = Settings.from_env()

    assert settings.model_id == "gemini-3.7-flash"
    assert settings.vertex_location == "global"


def test_case_document_round_trip_never_finalizes_a_grade():
    case = AssessmentCase.new("case-1", "gs://packets/case-1/input.json")

    restored = AssessmentCase.from_document(case.to_document())

    assert restored.case_id == "case-1"
    assert restored.packet_uri == "gs://packets/case-1/input.json"
    assert restored.status == "QUEUED"
    assert restored.next_action == "triage_packet"
    assert restored.finalized is False

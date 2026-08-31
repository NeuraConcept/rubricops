from app.config import Settings


def test_settings_loads_a_dedicated_teacher_token_audience(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "rubricops-test")
    monkeypatch.setenv("RUBRICOPS_PACKET_BUCKET", "rubricops-test-packets")
    monkeypatch.setenv("RUBRICOPS_TRIAGE_TOPIC", "rubricops-test-triage")
    monkeypatch.setenv("RUBRICOPS_API_AUDIENCE", "https://rubricops-api.example.run.app")
    monkeypatch.setenv("RUBRICOPS_TEACHER_AUDIENCE", "rubricops-teacher-client.apps.googleusercontent.com")

    settings = Settings.from_env()

    assert settings.api_audience == "https://rubricops-api.example.run.app"
    assert settings.teacher_audience == "rubricops-teacher-client.apps.googleusercontent.com"

import pytest

from app.auth import AuthenticationError, GoogleOidcTeacherAuthenticator


def test_google_oidc_authenticator_returns_a_stable_verified_teacher_identity():
    def verify_token(token: str, audience: str) -> dict[str, object]:
        assert token == "signed-token"
        assert audience == "https://rubricops.example.run.app"
        return {"sub": "google-subject-123", "email": "teacher@example.edu", "email_verified": True}

    principal = GoogleOidcTeacherAuthenticator(verify_token).authenticate(
        "signed-token", "https://rubricops.example.run.app"
    )

    assert principal.subject == "google-subject-123"
    assert principal.email == "teacher@example.edu"


def test_google_oidc_authenticator_rejects_an_unverified_or_incomplete_identity():
    authenticator = GoogleOidcTeacherAuthenticator(lambda *_: {"sub": "subject-only", "email_verified": False})

    with pytest.raises(AuthenticationError, match="verified email"):
        authenticator.authenticate("signed-token", "https://rubricops.example.run.app")

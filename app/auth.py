"""Verified Google identity extraction for private RubricOps teacher actions."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class AuthenticationError(ValueError):
    """Raised when a caller cannot supply a verified teacher identity."""


@dataclass(frozen=True)
class TeacherPrincipal:
    """Stable Google subject plus verified email used only for an authorized decision."""

    subject: str
    email: str


class GoogleOidcTeacherAuthenticator:
    """Verifies a Google-issued OIDC token before a teacher acts on a case."""

    def __init__(self, verifier: Callable[[str, str], dict[str, Any]] | None = None) -> None:
        self._verifier = verifier or self._verify_google_token

    def authenticate(self, token: str, audience: str) -> TeacherPrincipal:
        try:
            claims = self._verifier(token, audience)
        except Exception as error:
            raise AuthenticationError("teacher identity token could not be verified") from error
        subject = claims.get("sub")
        email = claims.get("email")
        if not isinstance(subject, str) or not subject:
            raise AuthenticationError("teacher identity token has no subject")
        if not isinstance(email, str) or not email or claims.get("email_verified") is not True:
            raise AuthenticationError("teacher identity token must contain a verified email")
        return TeacherPrincipal(subject=subject, email=email)

    @staticmethod
    def _verify_google_token(token: str, audience: str) -> dict[str, Any]:
        from google.auth.transport.requests import Request
        from google.oauth2 import id_token

        return id_token.verify_oauth2_token(token, Request(), audience=audience)

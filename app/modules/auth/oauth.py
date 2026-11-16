"""Verifies Google/Apple identity tokens from the native sign-in SDKs.

The app never holds a provider secret: it forwards the ID token and we check
its signature against the provider's public keys and its audience against our
client ids (GOOGLE_CLIENT_IDS / APPLE_AUDIENCES).
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Protocol

import jwt
import structlog
from anyio import to_thread
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from app.core.config import get_settings
from app.core.errors import unauthorized
from app.modules.auth.models import OAuthProvider

log = structlog.get_logger(__name__)

APPLE_ISSUER = "https://appleid.apple.com"
APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


@dataclass(frozen=True)
class VerifiedIdentity:
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


class IdTokenVerifier(Protocol):
    async def verify(self, provider: OAuthProvider, token: str) -> VerifiedIdentity: ...


def _rejected() -> Exception:
    return unauthorized("invalid_id_token", "Identity token is missing or invalid")


def _identity(claims: dict[str, Any]) -> VerifiedIdentity:
    verified = claims.get("email_verified")
    return VerifiedIdentity(
        subject=str(claims["sub"]),
        email=claims.get("email"),
        # Apple sends "true"/"false" strings, Google sends booleans.
        email_verified=verified is True or verified == "true",
        name=claims.get("name"),
    )


class ProviderIdTokenVerifier:
    def __init__(self) -> None:
        self._apple_jwks = jwt.PyJWKClient(APPLE_JWKS_URL, cache_keys=True)
        self._google_request = google_requests.Request()

    async def verify(self, provider: OAuthProvider, token: str) -> VerifiedIdentity:
        try:
            if provider is OAuthProvider.google:
                return await to_thread.run_sync(self._verify_google, token)
            return await to_thread.run_sync(self._verify_apple, token)
        except Exception as exc:
            log.info("id_token_rejected", provider=provider, reason=str(exc))
            raise _rejected() from exc

    def _verify_google(self, token: str) -> VerifiedIdentity:
        audiences = get_settings().google_client_ids
        if not audiences:
            raise ValueError("GOOGLE_CLIENT_IDS is not configured")
        claims = google_id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
            token, self._google_request, audience=audiences
        )
        if claims.get("iss") not in GOOGLE_ISSUERS:
            raise ValueError("wrong issuer")
        return _identity(claims)

    def _verify_apple(self, token: str) -> VerifiedIdentity:
        audiences = get_settings().apple_audiences
        if not audiences:
            raise ValueError("APPLE_AUDIENCES is not configured")
        key = self._apple_jwks.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], audience=audiences, issuer=APPLE_ISSUER
        )
        return _identity(claims)


@lru_cache
def get_id_token_verifier() -> IdTokenVerifier:
    return ProviderIdTokenVerifier()

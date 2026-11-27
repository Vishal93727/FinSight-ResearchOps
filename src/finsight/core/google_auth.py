"""Verification of Google Sign-In (Google Identity Services) ID tokens.

The browser obtains a signed ID token ("credential") from Google and sends it to the API.
The API never trusts the browser's claims: it verifies the RS256 signature against Google's
published signing keys and checks the issuer, audience (this application's OAuth client ID),
expiry and that Google has verified the e-mail address.
"""
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import jwt
from jwt import PyJWKClient

GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CLOCK_SKEW_SECONDS = 10


class GoogleTokenError(ValueError):
    """The credential is malformed, expired, mis-targeted or otherwise not acceptable."""


class GoogleVerificationUnavailable(RuntimeError):
    """Google's signing keys could not be fetched (network or upstream failure)."""


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str
    email: str
    full_name: str


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    return PyJWKClient(GOOGLE_JWKS_URL, cache_keys=True, lifespan=3600, timeout=8)


def _google_signing_key(credential: str) -> object:
    try:
        return _jwks_client().get_signing_key_from_jwt(credential).key
    except jwt.PyJWKClientConnectionError as exc:
        raise GoogleVerificationUnavailable("Could not reach Google to verify the sign-in") from exc
    except jwt.PyJWTError as exc:
        raise GoogleTokenError("Unrecognised Google credential") from exc


def verify_google_credential(
    credential: str,
    client_id: str,
    key_resolver: Callable[[str], object] | None = None,
) -> GoogleIdentity:
    """Return the verified Google identity or raise ``GoogleTokenError``.

    ``key_resolver`` exists so tests can supply a local key instead of calling Google.
    """
    if not client_id:
        raise GoogleTokenError("Google sign-in is not configured")
    key = (key_resolver or _google_signing_key)(credential)
    try:
        claims = jwt.decode(
            credential,
            key,
            algorithms=["RS256"],
            audience=client_id,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise GoogleTokenError("Google credential is invalid or expired") from exc
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise GoogleTokenError("Google credential has an unexpected issuer")
    email = str(claims.get("email") or "").strip().lower()
    verified = claims.get("email_verified")
    if not email or verified not in (True, "true"):
        raise GoogleTokenError("Your Google account does not have a verified e-mail address")
    name = str(claims.get("name") or "").strip() or email.split("@", 1)[0]
    return GoogleIdentity(subject=str(claims["sub"]), email=email, full_name=name[:160])

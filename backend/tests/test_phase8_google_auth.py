"""Google Sign-In: token verification rules and the /auth/google, /auth/config endpoints."""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from finsight.core.google_auth import GoogleTokenError, verify_google_credential

CLIENT_ID = "finsight-test.apps.googleusercontent.com"


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_credential(key, **overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "108234567890",
        "email": "Quant.Analyst@Example.com",
        "email_verified": True,
        "name": "Quant Analyst",
        "iat": now,
        "exp": now + 600,
    }
    claims.update(overrides)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


def resolver_for(key):
    public = key.public_key()
    return lambda _credential: public


def test_valid_credential_returns_normalised_identity(signing_key) -> None:
    identity = verify_google_credential(make_credential(signing_key), CLIENT_ID, resolver_for(signing_key))
    assert identity.email == "quant.analyst@example.com"
    assert identity.subject == "108234567890"
    assert identity.full_name == "Quant Analyst"


def test_name_falls_back_to_email_local_part(signing_key) -> None:
    credential = make_credential(signing_key, name=None)
    identity = verify_google_credential(credential, CLIENT_ID, resolver_for(signing_key))
    assert identity.full_name == "quant.analyst"


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-elses-app.apps.googleusercontent.com"},
        {"iss": "https://evil.example.com"},
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"email_verified": False},
        {"email": None},
    ],
    ids=["wrong-audience", "wrong-issuer", "expired", "unverified-email", "missing-email"],
)
def test_unacceptable_credentials_are_rejected(signing_key, overrides) -> None:
    credential = make_credential(signing_key, **overrides)
    with pytest.raises(GoogleTokenError):
        verify_google_credential(credential, CLIENT_ID, resolver_for(signing_key))


def test_credential_signed_by_another_key_is_rejected(signing_key) -> None:
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(GoogleTokenError):
        verify_google_credential(make_credential(attacker), CLIENT_ID, resolver_for(signing_key))


def test_hs256_downgrade_is_rejected(signing_key) -> None:
    forged = jwt.encode(
        {"iss": "accounts.google.com", "aud": CLIENT_ID, "sub": "1", "email": "a@b.co",
         "email_verified": True, "iat": int(time.time()), "exp": int(time.time()) + 60},
        "shared-secret-that-is-long-enough-for-hmac", algorithm="HS256",
    )
    with pytest.raises(GoogleTokenError):
        verify_google_credential(forged, CLIENT_ID, resolver_for(signing_key))


def test_unconfigured_client_id_is_rejected(signing_key) -> None:
    with pytest.raises(GoogleTokenError):
        verify_google_credential(make_credential(signing_key), "", resolver_for(signing_key))


# ---- API behaviour -------------------------------------------------------------------------

@pytest.fixture()
def google_settings(monkeypatch):
    from finsight.core.config import get_settings
    import app.api.v1.auth as auth_module

    configured = get_settings().model_copy(update={"google_client_id": CLIENT_ID, "allow_self_registration": True})
    monkeypatch.setattr(auth_module, "get_settings", lambda: configured)
    return configured


def fake_verifier(monkeypatch, *, email="new.user@example.com", subject="sub-1", name="New User"):
    import app.api.v1.auth as auth_module
    from finsight.core.google_auth import GoogleIdentity

    monkeypatch.setattr(
        auth_module, "verify_google_credential",
        lambda credential, client_id: GoogleIdentity(subject=subject, email=email, full_name=name),
    )


GOOGLE_BODY = {"credential": "x" * 40}


def test_config_reports_google_client_id_only_when_configured(client, google_settings) -> None:
    body = client.get("/api/v1/auth/config").json()
    assert body == {"allow_self_registration": True, "google_client_id": CLIENT_ID}


def test_google_login_creates_analyst_account_and_returns_token(client, google_settings, monkeypatch) -> None:
    fake_verifier(monkeypatch)
    response = client.post("/api/v1/auth/google", json=GOOGLE_BODY)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["email"] == "new.user@example.com"
    assert [role["key"] for role in body["user"]["roles"]] == ["RESEARCH_ANALYST"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    # Second sign-in reuses the same account.
    again = client.post("/api/v1/auth/google", json=GOOGLE_BODY)
    assert again.status_code == 200
    assert again.json()["user"]["id"] == body["user"]["id"]


def test_google_account_cannot_sign_in_with_a_password(client, google_settings, monkeypatch) -> None:
    fake_verifier(monkeypatch)
    assert client.post("/api/v1/auth/google", json=GOOGLE_BODY).status_code == 200
    login = client.post("/api/v1/auth/login", data={"username": "new.user@example.com", "password": "google$sub-1"})
    assert login.status_code == 401


def test_google_login_never_takes_over_a_password_account(client, google_settings, monkeypatch) -> None:
    client.post("/api/v1/auth/register", json={
        "email": "new.user@example.com", "full_name": "Pre Registered", "password": "A-strong-password-2026"})
    fake_verifier(monkeypatch)
    response = client.post("/api/v1/auth/google", json=GOOGLE_BODY)
    assert response.status_code == 409
    # The original password still works and the account was not altered.
    login = client.post("/api/v1/auth/login", data={"username": "new.user@example.com", "password": "A-strong-password-2026"})
    assert login.status_code == 200


def test_a_different_google_subject_cannot_use_an_existing_google_account(client, google_settings, monkeypatch) -> None:
    fake_verifier(monkeypatch, subject="sub-1")
    assert client.post("/api/v1/auth/google", json=GOOGLE_BODY).status_code == 200
    fake_verifier(monkeypatch, subject="sub-2")
    assert client.post("/api/v1/auth/google", json=GOOGLE_BODY).status_code == 409


def test_google_login_respects_disabled_self_registration(client, google_settings, monkeypatch) -> None:
    import app.api.v1.auth as auth_module

    monkeypatch.setattr(auth_module, "get_settings", lambda: google_settings.model_copy(update={"allow_self_registration": False}))
    fake_verifier(monkeypatch)
    assert client.post("/api/v1/auth/google", json=GOOGLE_BODY).status_code == 403


def test_invalid_google_credential_is_401(client, google_settings, monkeypatch) -> None:
    import app.api.v1.auth as auth_module

    def reject(credential, client_id):
        raise GoogleTokenError("Google credential is invalid or expired")

    monkeypatch.setattr(auth_module, "verify_google_credential", reject)
    assert client.post("/api/v1/auth/google", json=GOOGLE_BODY).status_code == 401


def test_google_login_is_503_when_not_configured(client, monkeypatch) -> None:
    from finsight.core.config import get_settings
    import app.api.v1.auth as auth_module

    monkeypatch.setattr(auth_module, "get_settings", lambda: get_settings().model_copy(update={"google_client_id": None}))
    assert client.post("/api/v1/auth/google", json=GOOGLE_BODY).status_code == 503
    assert client.get("/api/v1/auth/config").json()["google_client_id"] is None

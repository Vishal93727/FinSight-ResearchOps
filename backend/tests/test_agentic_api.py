"""Agentic API wiring: auth, run lifecycle, autonomy, schedules, provider honesty.

Needs the backend dependencies (FastAPI, SQLAlchemy). No network: provider keys are absent, so provider routes must report that honestly.
"""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models.entities import Role, User

PASSWORD = "A-strong-password-2026"


@pytest.fixture()
def api(client, db_session, monkeypatch):
    # Stores built on SessionLocal must use the same in-memory database as the request session.
    factory = sessionmaker(bind=db_session.get_bind(), autoflush=False, expire_on_commit=False)
    import app.api.v1.agentic as api_module
    import app.services.agentic_automation as automation
    import app.services.agentic_runtime as runtime
    import app.workers.agentic_tasks as tasks
    for module in (api_module, runtime, tasks):
        monkeypatch.setattr(module, "SessionLocal", factory, raising=False)
    monkeypatch.setattr(api_module, "enqueue_agentic_run", lambda run_id: queued.append(run_id))
    monkeypatch.setattr(api_module, "enqueue_agentic_schedule", lambda sid: queued.append(sid))
    queued: list[str] = []
    for key in ("anthropic_api_key", "alphavantage_api_key", "polygon_api_key", "fred_api_key"):
        monkeypatch.setattr(runtime.get_settings(), key, None, raising=False)

    def headers(role: str, email: str) -> dict:
        client.post("/api/v1/auth/register", json={"email": email, "full_name": role, "password": PASSWORD})
        user = db_session.scalar(select(User).where(User.email == email))
        requested_role = db_session.scalar(select(Role).where(Role.key == role))
        assert user is not None and requested_role is not None
        if requested_role not in user.roles:
            user.roles.clear()
            user.roles.append(requested_role)
        db_session.commit()
        token = client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD}).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return client, headers, queued, automation


def test_requires_authentication(api):
    client, *_ = api
    assert client.get("/api/v1/agentic/status").status_code in (401, 403)
    assert client.get("/api/v1/agents").status_code in (401, 403)


def test_status_and_agent_registry_default_to_deny(api):
    client, headers, *_ = api
    h = headers("RESEARCH_ANALYST", "a@example.com")
    status = client.get("/api/v1/agentic/status", headers=h).json()
    assert status["autonomy_level"] == 1 and status["capabilities"]["llm"] is False
    agents = client.get("/api/v1/agents", headers=h).json()
    assert len(agents) == 16 and not any(a["enabled"] for a in agents)
    assert all("submit_paper_order" not in a["allowed_tools"] for a in agents)


def test_run_is_created_queued_owned_and_cancellable(api):
    client, headers, queued, _ = api
    owner, other = headers("RESEARCH_ANALYST", "owner@example.com"), headers("RESEARCH_ANALYST", "other@example.com")
    body = {"ticker": "AAPL", "research_question": "What are the main risks?", "research_depth": "QUICK_SCAN", "idempotency_key": "idem-key-0001"}
    created = client.post("/api/v1/agentic/runs", json=body, headers=owner)
    assert created.status_code == 202, created.text
    run_id = created.json()["runs"][0]["run_id"]
    assert queued == [run_id]
    again = client.post("/api/v1/agentic/runs", json=body, headers=owner).json()
    assert again["created"] is False and queued == [run_id]              # idempotent: no second dispatch
    assert client.get(f"/api/v1/agentic/runs/{run_id}", headers=owner).status_code == 200
    assert client.get(f"/api/v1/agentic/runs/{run_id}", headers=other).status_code in (403, 404)
    assert client.post(f"/api/v1/agentic/runs/{run_id}/cancel", headers=owner).status_code == 200
    assert client.get(f"/api/v1/agentic/runs/{run_id}/report", headers=owner).status_code == 404


def test_viewer_cannot_start_runs(api):
    client, headers, *_ = api
    h = headers("READ_ONLY_VIEWER", "v@example.com")
    r = client.post("/api/v1/agentic/runs", json={"ticker": "AAPL", "research_question": "q?? ok"}, headers=h)
    assert r.status_code == 403


def test_only_admin_can_change_autonomy_and_agents(api):
    client, headers, *_ = api
    analyst, admin = headers("RESEARCH_ANALYST", "an@example.com"), headers("ADMIN", "ad@example.com")
    assert client.put("/api/v1/agentic/autonomy", json={"level": 2, "reason": "testing"}, headers=analyst).status_code == 403
    assert client.put("/api/v1/agents/news_analyst/enabled", json={"enabled": True}, headers=analyst).status_code == 403
    assert client.put("/api/v1/agentic/autonomy", json={"level": 2, "reason": "pilot of scheduled monitoring"}, headers=admin).status_code == 200
    assert client.get("/api/v1/agentic/autonomy", headers=admin).json()["level"] == 2


def test_schedules_are_validated_and_cannot_carry_orders(api):
    client, headers, *_ = api
    admin = headers("ADMIN", "sch@example.com")
    ok = {"name": "monitor", "kind": "MONITORING_CHECK", "interval_minutes": 60, "enabled": False, "config": {}}
    assert client.post("/api/v1/automation/schedules", json=ok, headers=admin).status_code == 422          # autonomy level 1
    client.put("/api/v1/agentic/autonomy", json={"level": 2, "reason": "enable monitoring pilot"}, headers=admin)
    assert client.post("/api/v1/automation/schedules", json=ok, headers=admin).status_code == 201
    bad = {**ok, "name": "bad", "config": {"place_order": {"symbol": "AAPL"}}}
    assert client.post("/api/v1/automation/schedules", json=bad, headers=admin).status_code == 422


def test_provider_routes_report_missing_configuration_instead_of_inventing_data(api):
    client, headers, *_ = api
    h = headers("READ_ONLY_VIEWER", "ro@example.com")
    q = client.get("/api/v1/market-data/quote/AAPL", headers=h)
    assert q.status_code == 503 and "price" not in q.text
    health = client.get("/api/v1/market-data/health", headers=h).json()
    assert health["providers"]["market_data"] == {"configured": False, "reachable": None, "error": "NOT_CONFIGURED"}


def test_evaluation_suite_passes_through_the_api(api):
    client, headers, *_ = api
    admin = headers("ADMIN", "ev@example.com")
    assert len(client.get("/api/v1/agentic/evaluation/cases", headers=admin).json()) == 9
    result = client.post("/api/v1/agentic/evaluation/run", headers=admin).json()
    assert result["passed"] == result["total"] == 9 and result["mode"] == "offline_fixture"

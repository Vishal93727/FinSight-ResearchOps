"""AgenticService against in-memory repository fakes (no database)."""
from datetime import UTC, datetime

import pytest

from finsight.agentic.autonomy import AutonomyLevel
from finsight.agentic.graph import InMemoryCheckpointStore
from finsight.agentic.service import AgenticService, ServiceError
from finsight.agentic.state import ResearchRequest, ResearchRunState, RunStatus

from test_pipeline_end_to_end import World, make  # noqa: E402  (shared fixtures)

NOW = datetime(2024, 6, 1, 15, 0, tzinfo=UTC)


class Repo:
    def __init__(self, store):
        self.store, self.rows, self.decisions, self.cancels, self.synced = store, {}, [], set(), 0
        self.watch = {"w1": ["TEST", "TEST"], "empty": []}

    def create(self, state, *, autonomy_level, idempotency_key, job_id):
        self.rows[state.run_id] = {"owner": state.request.user_id, "state": state, "key": idempotency_key}

    def find_by_idempotency(self, user_id, key):
        return next((k for k, v in self.rows.items() if v["owner"] == user_id and v["key"] == key), None)

    def owner(self, run_id):
        return self.rows.get(run_id, {}).get("owner")

    def status(self, run_id):
        return self.rows[run_id]["state"].status if run_id in self.rows else None

    def load_state(self, run_id):
        blob = self.store.load_latest(run_id)
        if blob:
            return ResearchRunState.model_validate_json(blob)
        return self.rows[run_id]["state"] if run_id in self.rows else None

    def sync(self, state):
        self.rows[state.run_id]["state"] = state
        self.synced += 1

    def request_cancel(self, run_id):
        self.cancels.add(run_id)

    def cancel_requested(self, run_id):
        return run_id in self.cancels

    def add_decision(self, run_id, decision, comment, reviewer_id):
        self.decisions.append((run_id, decision, comment, reviewer_id))

    def watchlist_symbols(self, user_id, wid):
        return self.watch.get(wid)

    def current_autonomy(self):
        return AutonomyLevel.ASSISTED_RESEARCH if hasattr(AutonomyLevel, "ASSISTED_RESEARCH") else AutonomyLevel(1)


def build():
    store = InMemoryCheckpointStore()
    repo = Repo(store)
    pipes = {}

    def factory(run_id, user_id):
        p = make(world=World(), store=store, cancel_check=repo.cancel_requested)
        pipes[run_id] = p
        return p
    return AgenticService(repo, factory, clock=lambda: NOW), repo, store


def req(**kw):
    return ResearchRequest(ticker="TEST", research_question="What drives margins?", user_id="ignored", data_cutoff=datetime(2024, 6, 1, tzinfo=UTC), **kw)


def test_submit_execute_review_roundtrip_and_idempotency():
    svc, repo, _ = build()
    sub = svc.submit(user_id="u1", request=req(), idempotency_key="k1")
    assert sub.created and sub.runs[0].request.user_id == "u1"      # owner comes from the session, not the payload
    run_id = sub.runs[0].run_id
    again = svc.submit(user_id="u1", request=req(), idempotency_key="k1")
    assert not again.created and again.runs[0].run_id == run_id
    assert svc.execute(run_id)["status"] == "awaiting_human_review"
    assert svc.execute(run_id)["noop"] is True                       # duplicate delivery is harmless
    done = svc.decide(run_id, decision="APPROVED", comment="ok", reviewer_id="r1", reviewer_roles=frozenset({"RESEARCH_ANALYST"}))
    assert done.status in (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED) and repo.decisions[0][1] == "APPROVED"


def test_decide_guards():
    svc, _, _ = build()
    rid = svc.submit(user_id="u1", request=req()).runs[0].run_id
    with pytest.raises(ServiceError) as e:
        svc.decide(rid, decision="APPROVED", comment="", reviewer_id="r", reviewer_roles=frozenset({"RESEARCH_ANALYST"}))
    assert e.value.status == 409                                     # not awaiting review yet
    svc.execute(rid)
    with pytest.raises(ServiceError) as e:
        svc.decide(rid, decision="APPROVED", comment="", reviewer_id="r", reviewer_roles=frozenset({"VIEWER"}))
    assert e.value.status == 403
    with pytest.raises(ServiceError) as e:
        svc.decide(rid, decision="REJECTED", comment="  ", reviewer_id="r", reviewer_roles=frozenset({"ADMIN"}))
    assert e.value.status == 422
    with pytest.raises(ServiceError):
        svc.decide(rid, decision="MAYBE", comment="x", reviewer_id="r", reviewer_roles=frozenset({"ADMIN"}))


def test_watchlist_fanout_and_missing_watchlist():
    svc, repo, _ = build()
    r = ResearchRequest(watchlist_id="w1", research_question="Outlook?", user_id="x", data_cutoff=datetime(2024, 6, 1, tzinfo=UTC))
    assert len(svc.submit(user_id="u1", request=r).runs) == 2
    with pytest.raises(ServiceError) as e:
        svc.submit(user_id="u1", request=r.model_copy(update={"watchlist_id": "nope"}))
    assert e.value.status == 404
    with pytest.raises(ServiceError) as e:
        svc.submit(user_id="u1", request=r.model_copy(update={"watchlist_id": "empty"}))
    assert e.value.status == 422


def test_cancel_rules_and_access_control():
    svc, repo, _ = build()
    rid = svc.submit(user_id="u1", request=req()).runs[0].run_id
    with pytest.raises(ServiceError) as e:
        svc.cancel(rid, actor_id="u2", actor_roles=frozenset({"RESEARCH_ANALYST"}))
    assert e.value.status == 403
    with pytest.raises(ServiceError) as e:
        svc.get(rid, actor_id="u2", actor_roles=frozenset({"RESEARCH_ANALYST"}))
    assert e.value.status == 403
    assert svc.get(rid, actor_id="u2", actor_roles=frozenset({"ADMIN"})).run_id == rid
    assert svc.cancel(rid, actor_id="u1", actor_roles=frozenset()) is RunStatus.CANCELLED
    with pytest.raises(ServiceError) as e:
        svc.cancel(rid, actor_id="u1", actor_roles=frozenset())
    assert e.value.status == 409
    with pytest.raises(ServiceError) as e:
        svc.get("missing", actor_id="u1", actor_roles=frozenset())
    assert e.value.status == 404


def test_execute_resumes_a_crashed_run_from_its_checkpoint():
    svc, repo, store = build()
    rid = svc.submit(user_id="u1", request=req()).runs[0].run_id
    repo.cancels.add(rid)                                           # simulate a worker stopping after the first stage
    first = svc.execute(rid)
    assert first["status"] == "cancelled"

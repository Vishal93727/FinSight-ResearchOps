"""Database-backed ``PlatformGateway``: lets agent tools read FinSight's own records (snapshots, experiments, risk,
governance, paper accounts, outcomes) and create *proposals only*.

Nothing here approves a hypothesis, promotes a model, submits an order or changes a limit. Tools that would need heavy
compute (training, backtests) are not offered; the Experiment Lab runs those after human approval.
Needs a real database; see the note in repository.py.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finsight.agentic import models as m
from finsight.agentic.contracts import AgentContext
from finsight.agentic.errors import AgentError, AgentErrorCode
from finsight.execution.models import PaperAccount, PaperFill, PaperLedgerEntry, PaperOrder, PaperPosition
from finsight.feedback.models import DriftAssessment, PredictionOutcome, ResearchSuggestion, StrategyPerformanceSnapshot
from finsight.features.models import FeatureSetVersion
from finsight.governance.models import ModelGovernanceDecision, ModelRiskReview, ModelVersion
from finsight.market_data.models import DataSnapshot
from finsight.research.agents.hypothesis import DECLARED_FEATURES
from finsight.research.hypotheses.models import ResearchHypothesis
from finsight.research.hypotheses.service import create_hypothesis
from finsight.risk.models import ExperimentRiskReview
from finsight.risk.policy import evaluate_backtest_risk
from finsight.experiments.models import ExperimentRun


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


def _fail(msg: str) -> AgentError:
    return AgentError(AgentErrorCode.TOOL_FAILED, msg, retryable=False)


class DbPlatformGateway:
    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self.factory = session_factory
        self._methods: dict[str, Callable[..., Any]] = {
            "get_available_features": self.get_available_features, "get_data_snapshot": self.get_data_snapshot, "inspect_feature_lineage": self.inspect_feature_lineage,
            "create_experiment_proposal": self.create_experiment_proposal, "get_approved_hypothesis": self.get_approved_hypothesis,
            "retrieve_experiment_results": self.retrieve_experiment_results, "retrieve_risk_assessment": self.retrieve_risk_assessment,
            "get_strategy_risk_metrics": self.retrieve_risk_assessment, "run_deterministic_risk_check": self.run_deterministic_risk_check,
            "get_model_lineage": self.get_model_lineage, "get_evaluation_history": self.get_evaluation_history, "inspect_approval_status": self.inspect_approval_status,
            "inspect_model_documentation": self.inspect_model_documentation, "get_paper_account": self.get_paper_account, "get_paper_positions": self.get_paper_positions,
            "calculate_paper_order_preview": self.paper_order_preview, "create_paper_order_proposal": self.create_paper_order_proposal, "inspect_paper_order": self.inspect_paper_order,
            "reconcile_paper_account": self.reconcile_paper_account, "get_portfolio_exposure": self.portfolio_exposure, "inspect_concentration": self.inspect_concentration,
            "run_scenario_analysis": self.scenario_analysis, "get_original_prediction": self.get_original_prediction, "calculate_prediction_error": self.prediction_error,
            "calculate_realised_performance": self.realised_performance, "calculate_model_drift": self.model_drift, "create_follow_up_suggestion": self.follow_up_suggestion,
        }

    def supports(self, tool: str) -> bool:
        return tool in self._methods

    def invoke(self, tool: str, ctx: AgentContext, arguments: dict[str, Any]) -> Any:
        db = self.factory()
        try:
            out = self._methods[tool](db, ctx, **arguments)
            db.commit()
            return out
        except AgentError:
            db.rollback()
            raise
        except TypeError as exc:
            db.rollback()
            raise _fail(f"bad arguments for {tool}: {exc}") from exc
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    # ------------------------------------------------------------------ quantitative
    def get_available_features(self, db: Session, ctx: AgentContext) -> dict:
        return {"features": list(DECLARED_FEATURES), "target": "target_next_day_return", "evaluation": "walk_forward_out_of_sample"}

    def get_data_snapshot(self, db: Session, ctx: AgentContext, symbol: str | None = None, snapshot_id: str | None = None) -> dict:
        q = select(DataSnapshot)
        q = q.where(DataSnapshot.id == snapshot_id) if snapshot_id else q.where(DataSnapshot.instrument_symbol == (symbol or "").upper()).order_by(DataSnapshot.created_at.desc())
        s = db.scalar(q.limit(1))
        if s is None:
            raise _fail("no data snapshot found")
        return {"id": s.id, "provider": s.provider_key, "symbol": s.instrument_symbol, "interval": s.interval, "start": s.start_date.isoformat(), "end": s.end_date.isoformat(),
                "rows": s.row_count, "sha256": s.sha256, "status": s.status}

    def inspect_feature_lineage(self, db: Session, ctx: AgentContext, feature_key: str) -> dict:
        f = db.scalar(select(FeatureSetVersion).where(FeatureSetVersion.feature_key == feature_key).order_by(FeatureSetVersion.version.desc()).limit(1))
        if f is None:
            raise _fail(f"feature set {feature_key!r} not found")
        return {"feature_key": f.feature_key, "version": f.version, "definition": f.definition, "source_snapshot_id": f.source_snapshot_id, "definition_sha256": f.definition_sha256}

    def create_experiment_proposal(self, db: Session, ctx: AgentContext, kind: str, proposal: dict) -> dict:
        """Creates a DRAFT hypothesis owned by the requesting user. Approval is a separate human action in Hypothesis Review."""
        h = create_hypothesis(db, owner_user_id=ctx.user_id, payload={"title": proposal["title"][:180], "symbol": proposal["symbol"], "thesis": proposal["thesis"],
                                                                       "rationale": f"[agent proposal: {kind}] " + proposal.get("rationale", ""), "evidence": proposal.get("evidence", [])})
        return {"hypothesis_id": h.id, "status": h.status, "next_step": "submit for human review in Hypothesis Review; no experiment runs before approval"}

    def get_approved_hypothesis(self, db: Session, ctx: AgentContext, symbol: str | None = None) -> list[dict]:
        q = select(ResearchHypothesis).where(ResearchHypothesis.status == "APPROVED")
        if symbol:
            q = q.where(ResearchHypothesis.symbol == symbol.upper())
        return [{"id": h.id, "title": h.title, "symbol": h.symbol, "thesis": h.thesis, "version": h.version} for h in db.scalars(q.order_by(ResearchHypothesis.updated_at.desc()).limit(20))]

    def retrieve_experiment_results(self, db: Session, ctx: AgentContext, run_id: str) -> dict:
        r = db.get(ExperimentRun, run_id)
        if r is None:
            raise _fail("experiment run not found")
        return {"run_id": r.id, "status": r.status, "metrics": r.metrics, "error": r.error_message}

    def retrieve_risk_assessment(self, db: Session, ctx: AgentContext, run_id: str) -> dict:
        r = db.scalar(select(ExperimentRiskReview).where(ExperimentRiskReview.run_id == run_id))
        if r is None:
            raise _fail("no risk review for this run")
        return {"decision": r.decision, "policy_version": r.policy_version, "limits": r.limits, "observed_metrics": r.observed_metrics, "breaches": r.breaches,
                "warnings": r.warnings, "deterministic": r.deterministic}

    def run_deterministic_risk_check(self, db: Session, ctx: AgentContext, metrics: dict) -> dict:
        return evaluate_backtest_risk(metrics)

    # ------------------------------------------------------------------ governance (read only)
    def _model(self, db: Session, model_version_id: str) -> ModelVersion:
        mv = db.get(ModelVersion, model_version_id)
        if mv is None:
            raise _fail("model version not found")
        return mv

    def get_model_lineage(self, db: Session, ctx: AgentContext, model_version_id: str) -> dict:
        mv = self._model(db, model_version_id)
        return {"model_key": mv.model_key, "version": mv.version, "family": mv.model_family, "source_evaluation_id": mv.source_evaluation_id, "dataset_snapshot_id": mv.dataset_snapshot_id,
                "feature_set_version_id": mv.feature_set_version_id, "artifact_sha256": mv.artifact_sha256, "state": mv.state}

    def get_evaluation_history(self, db: Session, ctx: AgentContext, model_key: str) -> list[dict]:
        return [{"id": v.id, "version": v.version, "state": v.state, "risk_decision": v.risk_decision, "metrics": v.metrics, "created_at": v.created_at.isoformat()}
                for v in db.scalars(select(ModelVersion).where(ModelVersion.model_key == model_key).order_by(ModelVersion.created_at.desc()).limit(20))]

    def inspect_approval_status(self, db: Session, ctx: AgentContext, model_version_id: str) -> dict:
        mv = self._model(db, model_version_id)
        review = db.scalar(select(ModelRiskReview).where(ModelRiskReview.model_version_id == model_version_id))
        decisions = db.scalars(select(ModelGovernanceDecision).where(ModelGovernanceDecision.model_version_id == model_version_id).order_by(ModelGovernanceDecision.created_at))
        return {"state": mv.state, "risk_decision": mv.risk_decision, "risk_breaches": review.breaches if review else None,
                "human_decisions": [{"decision": d.decision, "comment": d.comment, "at": d.created_at.isoformat()} for d in decisions]}

    def inspect_model_documentation(self, db: Session, ctx: AgentContext, model_version_id: str) -> dict:
        mv = self._model(db, model_version_id)
        return {"model_key": mv.model_key, "version": mv.version, "configuration": mv.configuration, "metrics": mv.metrics, "artifact_uri": mv.artifact_uri,
                "artifact_sha256": mv.artifact_sha256}

    # ------------------------------------------------------------------ paper trading (read, preview, proposal)
    def _account(self, db: Session, account_id: str) -> PaperAccount:
        a = db.get(PaperAccount, account_id)
        if a is None:
            raise _fail("paper account not found")
        return a

    def get_paper_account(self, db: Session, ctx: AgentContext, account_id: str) -> dict:
        a = self._account(db, account_id)
        return {"id": a.id, "name": a.name, "currency": a.currency, "cash": _f(a.cash_balance), "initial_cash": _f(a.initial_cash), "kill_switch": a.kill_switch,
                "limits": {"max_gross_exposure": a.max_gross_exposure, "max_symbol_exposure": a.max_symbol_exposure, "max_order_notional": _f(a.max_order_notional)},
                "fee_bps": a.fee_bps, "slippage_bps": a.slippage_bps, "simulation_only": True}

    def get_paper_positions(self, db: Session, ctx: AgentContext, account_id: str) -> list[dict]:
        self._account(db, account_id)
        return [{"symbol": p.symbol, "quantity": _f(p.quantity), "average_entry_price": _f(p.average_entry_price), "mark_price": _f(p.mark_price), "realized_pnl": _f(p.realized_pnl)}
                for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id, PaperPosition.quantity != 0))]

    def paper_order_preview(self, db: Session, ctx: AgentContext, account_id: str, symbol: str, side: str, quantity: float, reference_price: float) -> dict:
        a = self._account(db, account_id)
        if side not in ("BUY", "SELL") or quantity <= 0 or reference_price <= 0:
            raise _fail("side must be BUY/SELL and quantity and price positive")
        notional = quantity * reference_price
        fee = notional * a.fee_bps / 10_000
        equity = _f(a.cash_balance) + sum(float(p.quantity) * float(p.mark_price) for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id)))
        held = next((float(p.quantity) * float(p.mark_price) for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id, PaperPosition.symbol == symbol.upper()))), 0.0)
        problems = []
        if a.kill_switch:
            problems.append("account kill switch is on")
        if notional > float(a.max_order_notional):
            problems.append(f"notional {notional:,.2f} exceeds the order limit {float(a.max_order_notional):,.2f}")
        if side == "BUY" and notional + fee > float(a.cash_balance):
            problems.append("insufficient cash")
        if equity > 0 and (held + (notional if side == "BUY" else -notional)) / equity > a.max_symbol_exposure:
            problems.append("would exceed the per-symbol exposure limit")
        return {"symbol": symbol.upper(), "side": side, "quantity": quantity, "reference_price": reference_price, "notional": notional, "estimated_fee": fee,
                "slippage_bps_assumed": a.slippage_bps, "would_pass_account_limits": not problems, "problems": problems, "simulation_only": True,
                "note": "preview only; the real risk check runs again when a human submits the order"}

    def create_paper_order_proposal(self, db: Session, ctx: AgentContext, account_id: str, symbol: str, reference_price: float, quote_time: str, quantity: float,
                                    source_run_id: str | None = None, side: str = "BUY") -> dict:
        """Stores a PENDING proposal. It is not an order: nothing is filled, no cash or position changes."""
        from datetime import datetime
        preview = self.paper_order_preview(db, ctx, account_id, symbol, side, quantity, reference_price)
        p = m.AgenticPaperProposal(run_id=source_run_id, account_id=account_id, symbol=symbol.upper(), side=side, quantity=quantity, reference_price=reference_price,
                                   quote_time=datetime.fromisoformat(quote_time), status="PENDING_APPROVAL", risk_preview=preview, created_by=ctx.user_id)
        db.add(p)
        db.flush()
        return {"proposal_id": p.id, "status": p.status, "risk_preview": preview, "next_step": "a human reviews it and submits any order through Paper Trading"}

    def inspect_paper_order(self, db: Session, ctx: AgentContext, order_id: str) -> dict:
        o = db.get(PaperOrder, order_id)
        if o is None:
            raise _fail("order not found")
        return {"id": o.id, "symbol": o.symbol, "side": o.side, "quantity": _f(o.quantity), "reference_price": _f(o.simulation_reference_price), "fill_price": _f(o.fill_price),
                "status": o.status, "risk_check": o.risk_check, "rejection_reason": o.rejection_reason}

    def reconcile_paper_account(self, db: Session, ctx: AgentContext, account_id: str) -> dict:
        a = self._account(db, account_id)
        qty: dict[str, Decimal] = defaultdict(Decimal)
        cash = Decimal(a.initial_cash)
        for e in db.scalars(select(PaperLedgerEntry).where(PaperLedgerEntry.account_id == account_id)):
            qty[e.symbol] += e.quantity_delta
            cash += e.cash_delta
        fills = db.scalar(select(func.count(PaperFill.id)).where(PaperFill.account_id == account_id)) or 0
        issues = []
        pos = {p.symbol: p.quantity for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id))}
        for sym in sorted(set(qty) | set(pos)):
            if abs(Decimal(pos.get(sym, 0)) - qty.get(sym, Decimal(0))) > Decimal("0.00000001"):
                issues.append({"symbol": sym, "position_quantity": float(pos.get(sym, 0)), "ledger_quantity": float(qty.get(sym, 0))})
        cash_diff = float(Decimal(a.cash_balance) - cash)
        if abs(cash_diff) > 0.01:
            issues.append({"cash_difference": cash_diff})
        return {"reconciled": not issues, "issues": issues, "fills": fills, "ledger_cash": float(cash), "account_cash": float(a.cash_balance)}

    def portfolio_exposure(self, db: Session, ctx: AgentContext, account_id: str) -> dict:
        a = self._account(db, account_id)
        rows = [(p.symbol, float(p.quantity) * float(p.mark_price)) for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id)) if p.quantity != 0]
        gross = sum(abs(v) for _, v in rows)
        equity = float(a.cash_balance) + sum(v for _, v in rows)
        return {"equity": equity, "cash": float(a.cash_balance), "gross_exposure": gross / equity if equity > 0 else None,
                "weights": {s: v / equity for s, v in rows} if equity > 0 else {}, "marks_are_last_stored_prices": True}

    def inspect_concentration(self, db: Session, ctx: AgentContext, account_id: str) -> dict:
        exp = self.portfolio_exposure(db, ctx, account_id)
        w = sorted(((abs(v), k) for k, v in exp["weights"].items()), reverse=True)
        hhi = sum(v * v for v, _ in w)
        return {"top": [{"symbol": k, "weight": v} for v, k in w[:5]], "hhi": hhi, "effective_positions": (1 / hhi) if hhi else None}

    def scenario_analysis(self, db: Session, ctx: AgentContext, account_id: str, shocks: dict[str, float]) -> dict:
        """shocks: {"AAPL": -0.1, "*": -0.05}. Mechanical revaluation, not a forecast."""
        a = self._account(db, account_id)
        pnl, rows = 0.0, []
        for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id)):
            shock = shocks.get(p.symbol, shocks.get("*", 0.0))
            delta = float(p.quantity) * float(p.mark_price) * shock
            pnl += delta
            rows.append({"symbol": p.symbol, "shock": shock, "pnl": delta})
        equity = float(a.cash_balance) + sum(float(p.quantity) * float(p.mark_price) for p in db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id)))
        return {"pnl": pnl, "pnl_pct_of_equity": pnl / equity if equity > 0 else None, "positions": rows, "method": "linear revaluation of stored marks; not a forecast"}

    # ------------------------------------------------------------------ outcomes and feedback
    def get_original_prediction(self, db: Session, ctx: AgentContext, outcome_id: str) -> dict:
        o = db.get(PredictionOutcome, outcome_id)
        if o is None:
            raise _fail("outcome not found")
        return {"id": o.id, "symbol": o.instrument_symbol, "forecast_date": o.forecast_date.isoformat(), "realised_date": o.realised_date.isoformat(), "horizon_sessions": o.horizon_sessions,
                "predicted_return": o.predicted_return, "realised_return": o.realised_return, "benchmark_return": o.benchmark_return, "model_version_id": o.model_version_id}

    def prediction_error(self, db: Session, ctx: AgentContext, outcome_id: str) -> dict:
        o = self.get_original_prediction(db, ctx, outcome_id)
        err = o["realised_return"] - o["predicted_return"]
        return {"outcome_id": outcome_id, "error": err, "absolute_error": abs(err), "direction_correct": (o["predicted_return"] >= 0) == (o["realised_return"] >= 0),
                "excess_vs_benchmark": None if o["benchmark_return"] is None else o["realised_return"] - o["benchmark_return"]}

    def realised_performance(self, db: Session, ctx: AgentContext, strategy_key: str) -> dict:
        s = db.scalar(select(StrategyPerformanceSnapshot).where(StrategyPerformanceSnapshot.strategy_key == strategy_key).order_by(StrategyPerformanceSnapshot.created_at.desc()).limit(1))
        if s is None:
            raise _fail("no performance snapshot for this strategy")
        return {"strategy_key": strategy_key, "period_start": s.period_start.isoformat(), "period_end": s.period_end.isoformat(), "metrics": s.metrics}

    def model_drift(self, db: Session, ctx: AgentContext, model_version_id: str) -> dict:
        d = db.scalar(select(DriftAssessment).where(DriftAssessment.model_version_id == model_version_id).order_by(DriftAssessment.created_at.desc()).limit(1))
        if d is None:
            raise _fail("no drift assessment recorded for this model version")
        return {"overall_status": d.overall_status, "summary": d.summary, "assessed_at": d.created_at.isoformat()}

    def follow_up_suggestion(self, db: Session, ctx: AgentContext, title: str, rationale: str, suggested_action: str, source_type: str = "AGENT", source_id: str | None = None) -> dict:
        key = hashlib.sha256(f"{title}|{source_id}".encode()).hexdigest()
        existing = db.scalar(select(ResearchSuggestion).where(ResearchSuggestion.created_by == ctx.user_id, ResearchSuggestion.dedupe_key == key))
        if existing is not None:
            return {"suggestion_id": existing.id, "status": existing.status, "duplicate": True}
        s = ResearchSuggestion(title=title[:240], rationale=rationale, suggested_action=suggested_action, source_type=source_type[:32], source_id=source_id, dedupe_key=key,
                               created_by=ctx.user_id)
        db.add(s)
        db.flush()
        return {"suggestion_id": s.id, "status": s.status, "duplicate": False, "note": "PROPOSED; a human decides"}

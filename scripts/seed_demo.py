"""Create a LOCAL demo workspace with clearly synthetic data so the UI has something to show.

Run from the repository root:  PYTHONPATH=src:backend python scripts/seed_demo.py
Then sign in as demo@example.com with the password printed at the end.

This is for local demonstrations only. The prices are generated, every snapshot manifest says
``synthetic: true``, and the demo user holds every role. Never run it against a real database.
"""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.entities import DataProvider, DataSnapshot, Role, User
from finsight.execution.models import PaperAccount, PaperPosition
from finsight.experiments.models import Experiment, ExperimentRun
from finsight.experiments.registry import configuration_sha256
from finsight.experiments.runner import run_baseline_experiment
from finsight.features.models import FeatureSetVersion
from finsight.market_data.models import Instrument
from finsight.research.hypotheses.models import ResearchHypothesis

EMAIL, PASSWORD = "demo@example.com", "Demo-password-2026!"
OUT = Path("data/demo")
ROLES = [("ADMIN", "Administrator"), ("RESEARCH_ANALYST", "Research Analyst"), ("QUANT_RESEARCHER", "Quant Researcher"),
         ("RISK_REVIEWER", "Risk Reviewer"), ("PORTFOLIO_ANALYST", "Portfolio Analyst"), ("READ_ONLY_VIEWER", "Read-only Viewer")]
BASE = {"model_family": "baseline", "target": "next_day_return", "prediction_horizon_days": 1, "purge_gap_days": 1,
        "train_start": "2023-01-02", "train_end": "2023-12-29", "validation_start": "2024-01-02", "validation_end": "2024-03-29",
        "test_start": "2024-04-02", "test_end": "2025-06-30", "evaluation_mode": "holdout", "walk_forward_test_days": 63,
        "walk_forward_step_days": 63, "short_window": 10, "long_window": 40, "rsi_window": 14, "rsi_oversold": 30,
        "rsi_overbought": 70, "random_seed": 42, "commission_bps": 5, "slippage_bps": 5, "benchmark_symbol": "SPY"}


def bars(seed: int, drift: float) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.011, 640)))
    return pd.DataFrame({"date": pd.bdate_range("2023-01-02", periods=640), "open": close * 0.999, "high": close * 1.01,
                         "low": close * 0.99, "close": close, "volume": rng.integers(8_000_000, 20_000_000, 640)})


def snapshot(db, user, symbol: str, frame: pd.DataFrame) -> DataSnapshot:
    path = OUT / f"{symbol.lower()}.parquet"
    frame.to_parquet(path, index=False)
    item = DataSnapshot(provider_key="manual_upload", instrument_symbol=symbol, interval="1d", start_date=date(2023, 1, 2),
                        end_date=frame["date"].max().date(), status="READY", file_path=str(path), storage_format="parquet",
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest(), row_count=len(frame),
                        manifest={"timezone": "UTC", "synthetic": True}, created_by=user.id)
    db.add(item)
    db.flush()
    return item


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == EMAIL)):
            print("Demo user already exists; nothing to do.")
            return
        for key, name in ROLES:
            if not db.scalar(select(Role).where(Role.key == key)):
                db.add(Role(key=key, name=name, description="demo role"))
        for key, name, kind in (("manual_upload", "Manual upload", "MARKET_DATA"), ("sec_edgar", "SEC EDGAR", "FILINGS")):
            if not db.scalar(select(DataProvider).where(DataProvider.key == key)):
                db.add(DataProvider(key=key, display_name=name, provider_type=kind))
        db.commit()
    client = TestClient(app)
    client.post("/api/v1/auth/register", json={"email": EMAIL, "full_name": "Demo Researcher", "password": PASSWORD})
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == EMAIL))
        user.roles = list(db.scalars(select(Role)))
        for symbol, name, kind in (("MSFT", "Microsoft Corporation (synthetic prices)", "EQUITY"), ("SPY", "SPDR S&P 500 ETF (synthetic prices)", "ETF")):
            db.add(Instrument(symbol=symbol, name=name, exchange="NASDAQ", asset_type=kind))
        asset, bench = snapshot(db, user, "MSFT", bars(7, 0.0007)), snapshot(db, user, "SPY", bars(11, 0.0004))
        asset_frame, bench_frame = bars(7, 0.0007), bars(11, 0.0004)
        hypothesis = ResearchHypothesis(title="Does trend following beat buy-and-hold for MSFT?", symbol="MSFT",
                                        thesis="A moving-average trend rule may reduce drawdowns relative to buy-and-hold.",
                                        rationale="Synthetic demonstration hypothesis.", status="APPROVED", evidence=[],
                                        decision_note="Demo", version=3, owner_user_id=user.id)
        db.add(hypothesis)
        db.flush()
        feature = FeatureSetVersion(feature_key="demo_price_features", version=1, description="Demo feature set",
                                    definition={"features": ["return_1d"], "target": "next_day_return"},
                                    source_snapshot_id=asset.id, definition_sha256="d" * 64, created_by=user.id)
        db.add(feature)
        db.flush()
        for number, (name, baseline) in enumerate((("MSFT trend following", "moving_average_crossover"),
                                                   ("MSFT RSI mean reversion", "rsi_mean_reversion"),
                                                   ("MSFT buy and hold", "buy_and_hold")), start=1):
            config = {**BASE, "baseline": baseline}
            experiment = Experiment(name=name, hypothesis_id=hypothesis.id, instrument_symbol="MSFT",
                                    dataset_snapshot_id=asset.id, benchmark_snapshot_id=bench.id, feature_set_version_id=feature.id,
                                    configuration=config, configuration_sha256=configuration_sha256(config), status="DRAFT", created_by=user.id)
            db.add(experiment)
            db.flush()
            result = run_baseline_experiment(asset_frame, config, benchmark_bars=bench_frame)
            curve = OUT / f"equity_{number}.parquet"
            result.equity_curve.to_parquet(curve, index=False)
            db.add(ExperimentRun(experiment_id=experiment.id, run_number=1, status="SUCCEEDED", random_seed=42, metrics=result.metrics,
                                 artifacts={"equity_curve_path": str(curve), "equity_curve_sha256": hashlib.sha256(curve.read_bytes()).hexdigest(),
                                            "benchmark_snapshot_id": bench.id}))
        # Display-only paper account: positions are inserted directly with no orders or fills, so a
        # reconciliation run would (correctly) flag them. Real positions come only from approved orders.
        account = PaperAccount(name="Demo paper portfolio (display only)", initial_cash=Decimal("100000"),
                               cash_balance=Decimal("38000"), created_by=user.id)
        db.add(account)
        db.flush()
        for symbol, quantity, entry, mark in (("MSFT", 120, "410.00", "428.50"), ("SPY", 90, "520.00", "526.40")):
            db.add(PaperPosition(account_id=account.id, symbol=symbol, quantity=Decimal(quantity),
                                 average_entry_price=Decimal(entry), mark_price=Decimal(mark)))
        db.commit()
    token = client.post("/api/v1/auth/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    rng = np.random.default_rng(3)
    for i in range(16):
        predicted = float(rng.normal(0.002, 0.004))
        realised = float(0.5 * predicted + rng.normal(0.0, 0.006))
        day = pd.bdate_range("2025-05-01", periods=40)[i * 2]
        client.post("/api/v1/feedback/outcomes", headers=headers, json={
            "instrument_symbol": "MSFT", "forecast_date": str(day.date()), "realised_date": str((day + pd.offsets.BDay(1)).date()),
            "horizon_sessions": 1, "predicted_return": predicted, "realised_return": realised,
            "observation_source": "DEMO_SYNTHETIC", "idempotency_key": f"demo-outcome-{i:03d}"})
    reference = {"return_1d": list(map(float, rng.normal(0, 0.01, 200))), "volatility_20d": list(map(float, rng.normal(0.15, 0.02, 200)))}
    current = {"return_1d": list(map(float, rng.normal(0.0004, 0.011, 200))), "volatility_20d": list(map(float, rng.normal(0.24, 0.03, 200)))}
    client.post("/api/v1/feedback/drift/check", headers=headers, json={"reference_features": reference, "current_features": current})
    print(f"Seeded demo workspace. Sign in as {EMAIL} / {PASSWORD}")


if __name__ == "__main__":
    main()

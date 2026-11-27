"""Equity-curve endpoint: hash-verified artifact, benchmark alignment, downsampling and access rules."""
import hashlib
from datetime import date

import numpy as np
import pandas as pd
from sqlalchemy import select

from app.models.entities import DataSnapshot, Role, User
from finsight.experiments.models import Experiment, ExperimentRun
from finsight.experiments.registry import configuration_sha256
from finsight.experiments.runner import run_baseline_experiment
from finsight.features.models import FeatureSetVersion
from finsight.research.hypotheses.models import ResearchHypothesis

PASSWORD = "A-strong-password-2026"
CONFIG = {
    "model_family": "baseline", "baseline": "moving_average_crossover", "target": "next_day_return",
    "prediction_horizon_days": 1, "purge_gap_days": 1,
    "train_start": "2023-01-02", "train_end": "2023-06-30",
    "validation_start": "2023-07-04", "validation_end": "2023-08-31",
    "test_start": "2023-09-05", "test_end": "2024-07-15",
    "evaluation_mode": "holdout", "walk_forward_test_days": 63, "walk_forward_step_days": 63,
    "short_window": 5, "long_window": 20, "rsi_window": 14, "rsi_oversold": 30, "rsi_overbought": 70,
    "random_seed": 42, "commission_bps": 5, "slippage_bps": 5, "benchmark_symbol": "SPY",
}


def _bars(drift: float, phase: float) -> pd.DataFrame:
    index = np.arange(400, dtype=float)
    close = 100 + drift * index + 2.5 * np.sin(index / 8 + phase) + 0.7 * np.sin(index / 2.9)
    return pd.DataFrame({"date": pd.bdate_range("2023-01-02", periods=400), "open": close * 0.999,
                         "high": close * 1.012, "low": close * 0.988, "close": close, "volume": 1_000_000 + index * 10})


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot(db, user, symbol: str, bars: pd.DataFrame, path) -> DataSnapshot:
    bars.to_parquet(path, index=False)
    snapshot = DataSnapshot(
        provider_key="manual_upload", instrument_symbol=symbol, interval="1d", start_date=date(2023, 1, 2),
        end_date=date(2024, 7, 15), status="READY", file_path=str(path), storage_format="parquet",
        sha256=_sha(path), row_count=len(bars), manifest={"timezone": "UTC"}, created_by=user.id)
    db.add(snapshot)
    db.flush()
    return snapshot


def _setup(client, db_session, tmp_path, *, status: str = "SUCCEEDED"):
    email = "equity.curve@example.com"
    client.post("/api/v1/auth/register", json={"email": email, "full_name": "Quant", "password": PASSWORD})
    user = db_session.scalar(select(User).where(User.email == email))
    user.roles.append(db_session.scalar(select(Role).where(Role.key == "QUANT_RESEARCHER")))
    db_session.commit()
    token = client.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD}).json()["access_token"]
    asset, bench = _bars(0.08, 0.0), _bars(0.03, 1.3)
    asset_snapshot = _snapshot(db_session, user, "MSFT", asset, tmp_path / "msft.parquet")
    bench_snapshot = _snapshot(db_session, user, "SPY", bench, tmp_path / "spy.parquet")
    hypothesis = ResearchHypothesis(title="t", symbol="MSFT", thesis="Momentum may persist over the next session.",
                                    rationale="r", status="APPROVED", evidence=[], decision_note="ok", version=3,
                                    owner_user_id=user.id)
    db_session.add(hypothesis)
    db_session.flush()
    feature_set = FeatureSetVersion(feature_key="k", version=1, description="d",
                                    definition={"features": ["return_1d"], "target": "next_day_return"},
                                    source_snapshot_id=asset_snapshot.id, definition_sha256="c" * 64, created_by=user.id)
    db_session.add(feature_set)
    db_session.flush()
    experiment = Experiment(name="curve test", hypothesis_id=hypothesis.id, instrument_symbol="MSFT",
                            dataset_snapshot_id=asset_snapshot.id, benchmark_snapshot_id=bench_snapshot.id,
                            feature_set_version_id=feature_set.id, configuration=CONFIG,
                            configuration_sha256=configuration_sha256(CONFIG), status="DRAFT", created_by=user.id)
    db_session.add(experiment)
    db_session.flush()
    result = run_baseline_experiment(asset, CONFIG, benchmark_bars=bench)
    curve_path = tmp_path / "equity_curve.parquet"
    result.equity_curve.to_parquet(curve_path, index=False)
    run = ExperimentRun(experiment_id=experiment.id, run_number=1, status=status, random_seed=42,
                        metrics=result.metrics, artifacts={
                            "equity_curve_path": str(curve_path), "equity_curve_sha256": _sha(curve_path),
                            "benchmark_snapshot_id": bench_snapshot.id})
    db_session.add(run)
    db_session.commit()
    return {"Authorization": f"Bearer {token}"}, experiment, run, result, curve_path


def test_curve_returns_strategy_and_benchmark_over_the_same_dates(client, db_session, tmp_path) -> None:
    headers, experiment, run, result, _ = _setup(client, db_session, tmp_path)
    response = client.get(f"/api/v1/experiments/{experiment.id}/runs/{run.id}/equity-curve", headers=headers)
    assert response.status_code == 200
    body = response.json()
    points = body["points"]
    assert body["benchmark_symbol"] == "SPY" and body["downsampled"] is False
    assert [p["date"] for p in points] == sorted(p["date"] for p in points)
    assert len(points) == len(result.equity_curve)
    assert all(p["benchmark_equity"] is not None for p in points)
    assert abs(points[-1]["strategy_equity"] - (1.0 + result.metrics["total_return"])) < 1e-9
    assert abs(points[-1]["benchmark_equity"] - (1.0 + result.metrics["benchmark_total_return"])) < 1e-6
    assert all(p["drawdown"] <= 1e-12 for p in points)


def test_long_curves_are_downsampled_but_keep_both_endpoints(client, db_session, tmp_path) -> None:
    headers, experiment, run, result, _ = _setup(client, db_session, tmp_path)
    body = client.get(f"/api/v1/experiments/{experiment.id}/runs/{run.id}/equity-curve?max_points=50",
                      headers=headers).json()
    dates = pd.to_datetime(result.equity_curve["date"], utc=True)
    assert body["downsampled"] is True and len(body["points"]) <= 50 and body["total_points"] == len(dates)
    assert body["points"][0]["date"] == dates.min().date().isoformat()
    assert body["points"][-1]["date"] == dates.max().date().isoformat()


def test_a_modified_artifact_is_refused(client, db_session, tmp_path) -> None:
    headers, experiment, run, _, curve_path = _setup(client, db_session, tmp_path)
    curve_path.write_bytes(curve_path.read_bytes() + b"tamper")
    response = client.get(f"/api/v1/experiments/{experiment.id}/runs/{run.id}/equity-curve", headers=headers)
    assert response.status_code == 409 and "integrity" in response.json()["detail"]


def test_unfinished_runs_and_anonymous_callers_are_refused(client, db_session, tmp_path) -> None:
    headers, experiment, run, _, _ = _setup(client, db_session, tmp_path, status="RUNNING")
    url = f"/api/v1/experiments/{experiment.id}/runs/{run.id}/equity-curve"
    assert client.get(url, headers=headers).status_code == 404
    assert client.get(url).status_code in (401, 403)
    assert client.get(f"/api/v1/experiments/{experiment.id}/runs/no-such-run/equity-curve", headers=headers).status_code == 404

import { FormEvent, useEffect, useState } from 'react';
import { DriftPanel, PredictedRealisedPanel } from '../components/panels';
import { Activity, AlertTriangle, BrainCircuit, RefreshCw, ShieldAlert, Target, TrendingUp } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { Sparkline } from '../components/charts';
import { EmptyState, Kpi, PageHeader, Panel, Tabs } from '../components/ui';

const TABS = ['Performance', 'Drift Detection', 'Suggestions', 'Log Data'] as const;
type Tab = (typeof TABS)[number];
const numeric = (value: unknown): number | null => { const n = Number(value); return value == null || !Number.isFinite(n) ? null : n; };
const pctText = (value: unknown, digits = 2) => { const n = numeric(value); return n === null ? '—' : `${(n * 100).toFixed(digits)}%`; };

type Summary = {
  outcome_metrics: { sample_count: number; mae: number | null; rmse: number | null; mean_bias: number | null; directional_accuracy: number | null; directional_sample_count?: number };
  outcome_count: number;
  latest_outcomes: { id: string; symbol: string; forecast_date: string; realised_date: string; predicted: number; realised: number; error: number; benchmark: number | null }[];
  strategy_snapshots: { id: string; strategy_key: string; period_start: string; period_end: string; metrics: Record<string, number | string | null> }[];
  drift: { total: number; open: number; latest: { id: string; status: string; summary: { drifted_features?: number; review_features?: number }; created_at: string }[] };
  suggestions: { id: string; title: string; rationale: string; suggested_action: string; source_type: string; status: string; created_at: string }[];
  proposed_suggestions: number;
};

const today = new Date().toISOString().slice(0, 10);
const priorWeek = new Date(Date.now() - 7 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
const fmt = (value: number | null | undefined, digits = 4) => value == null ? '—' : value.toFixed(digits);

export function FeedbackMonitoringPage({ token, roles }: { token: string; roles: string[] }) {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [tab, setTab] = useState<Tab>('Performance');
  const [symbol, setSymbol] = useState('MSFT');
  const [forecastDate, setForecastDate] = useState(priorWeek);
  const [realisedDate, setRealisedDate] = useState(today);
  const [predicted, setPredicted] = useState('0.012');
  const [realised, setRealised] = useState('0.009');
  const [horizon, setHorizon] = useState('5');
  const [outcomeModelVersionId, setOutcomeModelVersionId] = useState('');
  const [outcomeRunId, setOutcomeRunId] = useState('');
  const [outcomePaperAccountId, setOutcomePaperAccountId] = useState('');
  const [benchmarkOutcome, setBenchmarkOutcome] = useState('');
  const [baseline, setBaseline] = useState('0.01,0.02,0.00,-0.01,0.015,0.006,-0.004,0.008,0.011,-0.003,0.005,0.009');
  const [current, setCurrent] = useState('0.10,0.12,0.08,0.13,0.09,0.11,0.14,0.07,0.12,0.10,0.08,0.13');
  const [strategyKey, setStrategyKey] = useState('baseline-momentum');
  const [experimentRunId, setExperimentRunId] = useState('');
  const [returnsText, setReturnsText] = useState('0.01,0.012,-0.004,0.008,0.006,0.011,-0.003,0.009');
  const [benchmarkText, setBenchmarkText] = useState('0.006,0.008,-0.002,0.007,0.004,0.008,-0.001,0.006');

  const canWrite = roles.some(role => ['ADMIN', 'QUANT_RESEARCHER', 'PORTFOLIO_ANALYST'].includes(role));
  const canDrift = roles.some(role => ['ADMIN', 'QUANT_RESEARCHER', 'RISK_REVIEWER'].includes(role));
  const canDecide = roles.some(role => ['ADMIN', 'QUANT_RESEARCHER'].includes(role));

  async function refresh() {
    setLoading(true);
    try {
      const value = await apiRequest<Summary>('/feedback/summary', { token });
      setSummary(value); setError('');
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to load monitoring data'); }
    finally { setLoading(false); }
  }
  useEffect(() => { void refresh(); }, [token]);

  async function recordOutcome(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      await apiRequest('/feedback/outcomes', { token, method: 'POST', body: JSON.stringify({
        instrument_symbol: symbol.trim().toUpperCase(), forecast_date: forecastDate, realised_date: realisedDate,
        horizon_sessions: Number(horizon), predicted_return: Number(predicted), realised_return: Number(realised),
        ...(benchmarkOutcome.trim() !== '' ? { benchmark_return: Number(benchmarkOutcome) } : {}),
        ...(outcomeModelVersionId.trim() ? { model_version_id: outcomeModelVersionId.trim() } : {}),
        ...(outcomeRunId.trim() ? { experiment_run_id: outcomeRunId.trim() } : {}),
        ...(outcomePaperAccountId.trim() ? { paper_account_id: outcomePaperAccountId.trim() } : {}),
        observation_source: 'MANUAL_RECONCILIATION', idempotency_key: `web-${Date.now()}-${symbol.trim().toUpperCase()}`,
      }) });
      setNotice('Realised outcome recorded and linked to the feedback ledger.'); await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to record outcome'); }
    finally { setBusy(false); }
  }

  async function checkDrift(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      const parse = (text: string) => text.split(',').map(item => Number(item.trim()));
      const base = parse(baseline); const now = parse(current);
      if (base.some(Number.isNaN) || now.some(Number.isNaN)) throw new Error('Drift samples must be comma-separated numbers.');
      await apiRequest('/feedback/drift/check', { token, method: 'POST', body: JSON.stringify({
        reference_features: { daily_return: base }, current_features: { daily_return: now },
      }) });
      setNotice('Feature drift assessment saved. A drift flag is a review trigger, not an automatic retraining decision.'); await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to assess drift'); }
    finally { setBusy(false); }
  }

  async function evaluateStrategy(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      const parse = (text: string) => text.split(',').map(item => Number(item.trim()));
      const values = parse(returnsText); const benchmark = parse(benchmarkText);
      if (values.some(Number.isNaN) || benchmark.some(Number.isNaN)) throw new Error('Returns must be comma-separated decimal values.');
      await apiRequest('/feedback/strategies/evaluate', { token, method: 'POST', body: JSON.stringify({
        strategy_key: strategyKey, period_start: `${forecastDate}T00:00:00Z`, period_end: `${realisedDate}T23:59:59Z`,
        returns: values, benchmark_returns: benchmark, source_reference: 'Feedback Monitoring UI',
      }) });
      setNotice('Strategy monitoring snapshot saved.'); await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to evaluate strategy'); }
    finally { setBusy(false); }
  }


  async function evaluateCompletedRun(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      const result = await apiRequest<{ strategy_key: string; metrics: Record<string, number | string | null> }>('/feedback/strategies/evaluate-run', {
        token, method: 'POST', body: JSON.stringify({ experiment_run_id: experimentRunId.trim() }),
      });
      setNotice(`Imported ${result.strategy_key} from a hash-verified completed experiment run.`);
      setExperimentRunId(''); await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to import completed backtest run'); }
    finally { setBusy(false); }
  }

  async function generateSuggestions() {
    setBusy(true); setError(''); setNotice('');
    try { await apiRequest('/feedback/suggestions/generate', { token, method: 'POST' }); setNotice('Follow-up research suggestions generated.'); await refresh(); }
    catch (err) { setError(err instanceof Error ? err.message : 'Unable to generate suggestions'); }
    finally { setBusy(false); }
  }

  async function decideSuggestion(id: string, status: 'ACCEPTED' | 'DISMISSED') {
    setBusy(true); setError('');
    try { await apiRequest(`/feedback/suggestions/${id}/decision`, { token, method: 'POST', body: JSON.stringify({ status, comment: status === 'ACCEPTED' ? 'Accepted for research backlog review.' : 'Dismissed after review.' }) }); await refresh(); }
    catch (err) { setError(err instanceof Error ? err.message : 'Unable to update suggestion'); }
    finally { setBusy(false); }
  }

  const metrics = summary?.outcome_metrics;
  const history = [...(summary?.strategy_snapshots ?? [])].sort((a, b) => a.period_end.localeCompare(b.period_end));
  const latestSnapshot = history[history.length - 1];
  const latestMetrics = latestSnapshot?.metrics;
  const latestByStrategy = Object.values(history.reduce<Record<string, (typeof history)[number]>>((acc, row) => ({ ...acc, [row.strategy_key]: row }), {}));
  const attributionTotal = latestByStrategy.reduce((sum, row) => sum + Math.abs(Number(row.metrics.cumulative_return) || 0), 0) || 1;
  return <>
    <PageHeader title="Feedback & Monitoring" subtitle="Track performance, detect drift and turn monitoring evidence into follow-up research."
      action={<button className="secondary-button" onClick={() => void refresh()}><RefreshCw size={13} /> Refresh</button>} />
    {error && <p className="error-banner">{error}</p>}{notice && <p className="success-banner">{notice}</p>}
    <Tabs tabs={TABS} active={tab} onChange={setTab} />
    {tab === 'Performance' && <>
    <section className="ds-kpis ds-kpis-strip" aria-label="Latest strategy window">
      <Kpi icon={<TrendingUp size={15} />} label="Cumulative return" value={pctText(latestMetrics?.cumulative_return)} tone={Number(latestMetrics?.cumulative_return) >= 0 ? 'up' : 'down'} sub={latestSnapshot ? latestSnapshot.strategy_key : 'No strategy window yet'} spark={<Sparkline values={history.map(row => Number(row.metrics.cumulative_return))} />} />
      <Kpi icon={<Activity size={15} />} label="Sharpe ratio" value={fmt(numeric(latestMetrics?.annualized_sharpe), 2)} sub="Annualised, 252 periods" spark={<Sparkline values={history.map(row => Number(row.metrics.annualized_sharpe))} />} />
      <Kpi icon={<Target size={15} />} label="Win rate" value={pctText(latestMetrics?.win_rate, 1)} sub={`${metrics?.directional_sample_count ?? 0} forecast directions scored`} spark={<Sparkline values={history.map(row => Number(row.metrics.win_rate))} />} />
      <Kpi icon={<ShieldAlert size={15} />} label="Max drawdown" value={pctText(latestMetrics?.max_drawdown)} tone="down" sub="Peak to trough" spark={<Sparkline color="#ff8585" values={history.map(row => Number(row.metrics.max_drawdown))} />} />
      <Kpi icon={<AlertTriangle size={15} />} label="Open drift flags" value={String(summary?.drift.open ?? 0)} tone={(summary?.drift.open ?? 0) > 0 ? 'down' : 'neutral'} sub={`${summary?.proposed_suggestions ?? 0} research proposals`} />
    </section>
    <div className="ds-grid-even">
      <PredictedRealisedPanel outcomes={summary?.latest_outcomes ?? []} />
      <DriftPanel token={token} refreshKey={summary?.drift.total ?? 0} />
    </div>
    <Panel title="Strategy attribution" action={<span className="tag">{history.length} monitored windows</span>}>
      {latestByStrategy.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Strategy</th><th>Period</th><th className="num">Return</th><th className="num">Sharpe</th><th className="num">Max drawdown</th><th>Contribution</th></tr></thead><tbody>{latestByStrategy.map(row => { const ret = Number(row.metrics.cumulative_return); return <tr key={row.id}><td><strong>{row.strategy_key}</strong></td><td>{row.period_start.slice(0, 10)} → {row.period_end.slice(0, 10)}</td><td className={`num ${ret >= 0 ? 'pos' : 'neg'}`}>{pctText(ret)}</td><td className="num">{fmt(numeric(row.metrics.annualized_sharpe), 2)}</td><td className="num neg">{pctText(row.metrics.max_drawdown)}</td><td><div className="ds-share"><i style={{ width: `${Math.min(100, (Math.abs(ret) / attributionTotal) * 100)}%` }} /><span>{((Math.abs(ret) / attributionTotal) * 100).toFixed(1)}%</span></div></td></tr>; })}</tbody></table></div>
        : <EmptyState>No strategy monitoring snapshots yet. Save a performance window or import a completed backtest in the Log Data tab.</EmptyState>}
    </Panel>
    <Panel title="Prediction versus realised" action={<span className="tag">Latest records</span>}>
      {summary?.latest_outcomes.length
        ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Symbol</th><th>Forecast date</th><th>Realised date</th><th className="num">Predicted</th><th className="num">Realised</th><th className="num">Error</th></tr></thead><tbody>{summary.latest_outcomes.map(row => <tr key={row.id}><td><strong>{row.symbol}</strong></td><td>{row.forecast_date}</td><td>{row.realised_date}</td><td className="num">{fmt(row.predicted, 4)}</td><td className="num">{fmt(row.realised, 4)}</td><td className={`num ${row.error > 0 ? 'neg' : 'pos'}`}>{fmt(row.error, 4)}</td></tr>)}</tbody></table></div>
        : <EmptyState>No realised outcomes have been recorded yet.</EmptyState>}
    </Panel>
    </>}
    {tab === 'Drift Detection' && <>
    <DriftPanel token={token} refreshKey={summary?.drift.total ?? 0} />
    {canDrift && <section className="panel"><div className="panel-title"><h3><AlertTriangle size={15}/> Feature drift check</h3><span className="tag">PSI + KS diagnostic</span></div><p className="muted small">Compare at least 10 reference and current numeric observations per feature. A drift signal prompts investigation; it never automatically promotes, rolls back or retrains a model.</p>
      <form className="phase5-form phase5-drift-form" onSubmit={checkDrift}>
        <label>Reference sample (comma-separated)<textarea rows={2} value={baseline} onChange={e => setBaseline(e.target.value)}/></label>
        <label>Current sample (comma-separated)<textarea rows={2} value={current} onChange={e => setCurrent(e.target.value)}/></label>
        <button className="primary-button" disabled={busy}>Run drift check</button>
      </form>
    </section>}
      <section className="panel"><h3>Latest drift assessments</h3>{summary?.drift.latest.map(row => <div className="list-row" key={row.id}><div><strong>{row.status}</strong><small>{row.summary.drifted_features ?? 0} drifted · {row.summary.review_features ?? 0} review features</small></div><span className={`run-status ${row.status.toLowerCase()}`}>{row.status}</span></div>)}{!summary?.drift.latest.length && <div className="empty-state">No feature drift assessments yet.</div>}</section>
    </>}
    {tab === 'Suggestions' && <>
    <section className="panel"><div className="panel-title"><h3><BrainCircuit size={15}/> Follow-up research suggestions</h3>{canDrift && <button className="secondary-button" disabled={busy} onClick={() => void generateSuggestions()}>Generate suggestions</button>}</div>
      {summary?.suggestions.map(item => <div className="phase5-suggestion" key={item.id}><div><strong>{item.title}</strong><small>{item.rationale}</small><p>{item.suggested_action}</p></div><div className="phase5-suggestion-actions"><span className={`run-status ${item.status.toLowerCase()}`}>{item.status}</span>{canDecide && item.status === 'PROPOSED' && <><button className="secondary-button" disabled={busy} onClick={() => void decideSuggestion(item.id, 'ACCEPTED')}>Accept</button><button className="secondary-button" disabled={busy} onClick={() => void decideSuggestion(item.id, 'DISMISSED')}>Dismiss</button></>}</div></div>)}{!summary?.suggestions.length && <div className="empty-state">No follow-up suggestions generated yet.</div>}
    </section>
    </>}
    {tab === 'Log Data' && <>
    {canWrite && <div className="phase5-grid">
      <section className="panel"><div className="panel-title"><h3><Target size={15}/> Record realised outcome</h3><span className="tag">Manual reconciliation</span></div><p className="muted small">Record a forecast and its realised return after the evaluation horizon. Optional model/run/account lineage can also be submitted through the API.</p>
        <form className="phase5-form" onSubmit={recordOutcome}>
          <label>Instrument<input value={symbol} onChange={e => setSymbol(e.target.value)} required maxLength={32}/></label>
          <label>Forecast date<input type="date" value={forecastDate} onChange={e => setForecastDate(e.target.value)} required/></label>
          <label>Realised date<input type="date" value={realisedDate} onChange={e => setRealisedDate(e.target.value)} required min={forecastDate}/></label>
          <label>Horizon (sessions)<input type="number" min="1" max="252" value={horizon} onChange={e => setHorizon(e.target.value)} required/></label>
          <label>Predicted return<input type="number" step="0.0001" value={predicted} onChange={e => setPredicted(e.target.value)} required/></label>
          <label>Realised return<input type="number" step="0.0001" value={realised} onChange={e => setRealised(e.target.value)} required/></label>
          <label>Benchmark return (optional)<input type="number" step="0.0001" value={benchmarkOutcome} onChange={e => setBenchmarkOutcome(e.target.value)} /></label>
          <label>Model version ID (optional)<input value={outcomeModelVersionId} onChange={e => setOutcomeModelVersionId(e.target.value)} maxLength={36} /></label>
          <label>Experiment run ID (optional)<input value={outcomeRunId} onChange={e => setOutcomeRunId(e.target.value)} maxLength={36} /></label>
          <label>Paper account ID (optional)<input value={outcomePaperAccountId} onChange={e => setOutcomePaperAccountId(e.target.value)} maxLength={36} /></label>
          <button className="primary-button" disabled={busy}>Save outcome</button>
        </form>
      </section>
      <section className="panel"><div className="panel-title"><h3><Activity size={15}/> Evaluate strategy window</h3><span className="tag">Cost-adjusted returns expected</span></div>
        <form className="phase5-form" onSubmit={evaluateStrategy}>
          <label>Strategy key<input value={strategyKey} onChange={e => setStrategyKey(e.target.value)} required/></label>
          <label>Period start<input type="date" value={forecastDate} onChange={e => setForecastDate(e.target.value)} required/></label>
          <label>Period end<input type="date" value={realisedDate} onChange={e => setRealisedDate(e.target.value)} required min={forecastDate}/></label>
          <label className="phase5-wide">Strategy returns<textarea rows={2} value={returnsText} onChange={e => setReturnsText(e.target.value)}/></label>
          <label className="phase5-wide">Benchmark returns<textarea rows={2} value={benchmarkText} onChange={e => setBenchmarkText(e.target.value)}/></label>
          <button className="primary-button" disabled={busy}>Save performance snapshot</button>
        </form>
      </section>
    </div>}
    {canWrite && <section className="panel"><div className="panel-title"><h3><Activity size={15}/> Import a completed backtest</h3><span className="tag">Pinned run artifact</span></div><p className="muted small">Derive monitoring metrics directly from a successful Phase 2 run. The API verifies artifact path ownership and SHA-256 before reading the equity curve.</p><form className="phase5-form phase5-run-import" onSubmit={evaluateCompletedRun}><label className="phase5-wide">Experiment run ID<input value={experimentRunId} onChange={event => setExperimentRunId(event.target.value)} required minLength={1} maxLength={36} placeholder="Paste a completed experiment run ID" /></label><button className="primary-button" disabled={busy || !experimentRunId.trim()}>Import and evaluate run</button></form></section>}
    </>}
  </>;
}

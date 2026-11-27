import { useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../lib/api';
import { Histogram, LineChart, PairedBarChart } from './charts';
import { EmptyState, Kpi, Panel, Pill } from './ui';

type CurvePoint = { date: string; strategy_equity: number; benchmark_equity: number | null; drawdown: number };
type Curve = { benchmark_symbol: string | null; total_points: number; downsampled: boolean; points: CurvePoint[] };
export type RunSummary = {
  symbol: string; strategy: string; evaluationMode: string; benchmarkPinned: boolean; configurationSha: string;
  runNumber: number; status: string; riskDecision: string | null;
  totalReturn?: number | null; annualizedReturn?: number | null; sharpe?: number | null; maxDrawdown?: number | null;
  volatility?: number | null; benchmarkReturn?: number | null; informationRatio?: number | null;
};
const pct = (value: number | null | undefined, digits = 2) => (typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(digits)}%` : '—');
const num = (value: number | null | undefined, digits = 2) => (typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—');
const axisPct = (value: number) => `${value.toFixed(0)}%`;

/** Detailed view of one completed backtest, computed from the run's hash-verified equity-curve artifact. */
export function RunDetail({ token, experimentId, runId, summary }: { token: string; experimentId: string; runId: string; summary: RunSummary }) {
  const [curve, setCurve] = useState<Curve | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true; setCurve(null); setError('');
    apiRequest<Curve>(`/experiments/${experimentId}/runs/${runId}/equity-curve`, { token })
      .then(value => { if (live) setCurve(value); })
      .catch(err => { if (live) setError(err instanceof Error ? err.message : 'Unable to load the equity curve'); });
    return () => { live = false; };
  }, [token, experimentId, runId]);

  const derived = useMemo(() => {
    if (!curve || curve.points.length < 2) return null;
    const pts = curve.points;
    const eq = pts.map(p => p.strategy_equity);
    const drawdowns = pts.map(p => p.drawdown).filter(d => d < 0);
    const stepReturns = eq.slice(1).map((v, i) => v / eq[i] - 1);
    const monthly = new Map<string, { s: number; b: number | null; prevS: number; prevB: number | null }>();
    pts.forEach((p, i) => {
      const key = p.date.slice(0, 7);
      const entry = monthly.get(key);
      if (!entry) monthly.set(key, { s: p.strategy_equity, b: p.benchmark_equity, prevS: i > 0 ? pts[i - 1].strategy_equity : p.strategy_equity, prevB: i > 0 ? pts[i - 1].benchmark_equity : p.benchmark_equity });
      else { entry.s = p.strategy_equity; entry.b = p.benchmark_equity; }
    });
    const months = Array.from(monthly.entries()).slice(-24).map(([label, m]) => ({ label, s: (m.s / m.prevS - 1) * 100, b: m.b !== null && m.prevB !== null ? (m.b / m.prevB - 1) * 100 : null }));
    return { first: eq[0], final: eq[eq.length - 1], peak: Math.max(...eq), lowest: Math.min(...eq), avgDrawdown: drawdowns.length ? drawdowns.reduce((s, v) => s + v, 0) / drawdowns.length : 0, stepReturns, months, start: pts[0].date, end: pts[pts.length - 1].date };
  }, [curve]);

  const labels = curve?.points.map(p => p.date) ?? [];
  const hasBenchmark = curve?.points.some(p => p.benchmark_equity !== null) ?? false;
  return <>
    {error && <p className="error-banner" role="alert">{error}</p>}
    <div className="ds-run-layout">
      <div className="ds-run-kpis">
        <Kpi label="Total return" value={pct(summary.totalReturn)} tone={(summary.totalReturn ?? 0) >= 0 ? 'up' : 'down'} sub={`CAGR: ${pct(summary.annualizedReturn)}`} />
        <Kpi label="Avg. drawdown" value={derived ? pct(derived.avgDrawdown) : '—'} tone="down" sub="Mean of drawdown periods" />
        <Kpi label="Max drawdown" value={pct(summary.maxDrawdown)} tone="down" sub="Peak to trough" />
        <Kpi label="Sharpe ratio" value={num(summary.sharpe)} sub={`Volatility: ${pct(summary.volatility)}`} />
      </div>
      <Panel title="Cumulative return" className="ds-run-chart">
        {!curve && !error && <EmptyState>Loading the stored equity curve…</EmptyState>}
        {curve && <LineChart labels={labels} height={300} format={axisPct} baseline={0} ariaLabel="Cumulative return of the strategy and benchmark"
          series={[{ name: `Backtest #${summary.runNumber}`, color: '#4cc9f0', values: curve.points.map(p => (p.strategy_equity - 1) * 100) },
            ...(hasBenchmark ? [{ name: `${curve.benchmark_symbol ?? 'Benchmark'} benchmark`, color: '#f6c177', values: curve.points.map(p => (p.benchmark_equity === null ? null : (p.benchmark_equity - 1) * 100)) }] : [])]} />}
      </Panel>
      <aside className="ds-panel ds-run-status" aria-label="Run status">
        <header><h2>Status</h2></header>
        <dl>
          <div><dt>Label</dt><dd>{summary.symbol} · {summary.strategy}</dd></div>
          <div><dt>Status</dt><dd><Pill status={summary.status} /></dd></div>
          <div><dt>Risk review</dt><dd><Pill status={summary.riskDecision === 'PASS' ? 'PASS' : summary.riskDecision === 'REJECT' ? 'REJECTED' : summary.riskDecision ?? 'PENDING'}>{summary.riskDecision ?? 'Pending'}</Pill></dd></div>
          <div><dt>Evaluation</dt><dd>{summary.evaluationMode.replaceAll('_', ' ')}</dd></div>
          <div><dt>Config SHA-256</dt><dd className="mono">{summary.configurationSha.slice(0, 12)}…</dd></div>
          {derived && <><div><dt>Start date</dt><dd>{derived.start}</dd></div><div><dt>End date</dt><dd>{derived.end}</dd></div></>}
        </dl>
        {derived && <><h3 className="ds-subhead">Equity (start = 1.00)</h3>
          <dl><div><dt>Final</dt><dd>{derived.final.toFixed(3)}</dd></div><div><dt>Peak</dt><dd>{derived.peak.toFixed(3)}</dd></div><div><dt>Lowest</dt><dd>{derived.lowest.toFixed(3)}</dd></div></dl></>}
        <h3 className="ds-subhead">Risk &amp; reward</h3>
        <dl><div><dt>Benchmark return</dt><dd>{summary.benchmarkPinned ? pct(summary.benchmarkReturn) : 'Not pinned'}</dd></div><div><dt>Information ratio</dt><dd>{num(summary.informationRatio)}</dd></div><div><dt>Annualised volatility</dt><dd>{pct(summary.volatility)}</dd></div></dl>
      </aside>
    </div>
    <div className="ds-grid-even">
      <Panel title="Monthly returns vs benchmark">
        {derived ? <PairedBarChart labels={derived.months.map(m => m.label.slice(2))} a={derived.months.map(m => m.s)} b={derived.months.map(m => m.b)} nameA="Strategy" nameB="Benchmark" format={v => `${v.toFixed(0)}%`} ariaLabel="Monthly strategy and benchmark returns" /> : <EmptyState>Waiting for the equity curve.</EmptyState>}
      </Panel>
      <Panel title="Returns distribution">
        {derived ? <Histogram values={derived.stepReturns.map(v => v * 100)} format={v => `${v.toFixed(1)}%`} ariaLabel="Distribution of per-observation strategy returns" /> : <EmptyState>Waiting for the equity curve.</EmptyState>}
        {curve?.downsampled && <p className="ds-note">Curve sampled to {curve.points.length} of {curve.total_points} points; returns are between sampled observations.</p>}
      </Panel>
    </div>
  </>;
}

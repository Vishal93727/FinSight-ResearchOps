import { useEffect, useState } from 'react';
import { apiRequest } from '../lib/api';
import { LineChart, Meter } from './charts';
import { EmptyState, Panel, Pill } from './ui';

type CurvePoint = { date: string; strategy_equity: number; benchmark_equity: number | null; drawdown: number };
type Curve = { benchmark_symbol: string | null; total_points: number; downsampled: boolean; points: CurvePoint[] };

const pct = (value: number) => `${value.toFixed(1)}%`;

export function EquityCurvePanel({ token, experimentId, runId, title = 'Strategy vs benchmark' }: {
  token: string; experimentId: string; runId: string; title?: string;
}) {
  const [curve, setCurve] = useState<Curve | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    setCurve(null);
    setError('');
    apiRequest<Curve>(`/experiments/${experimentId}/runs/${runId}/equity-curve`, { token })
      .then(value => { if (live) setCurve(value); })
      .catch(err => { if (live) setError(err instanceof Error ? err.message : 'Unable to load the equity curve'); });
    return () => { live = false; };
  }, [token, experimentId, runId]);

  const labels = curve?.points.map(p => p.date) ?? [];
  const hasBenchmark = curve?.points.some(p => p.benchmark_equity !== null) ?? false;
  return (
    <Panel title={title}>
      {error && <p className="error" role="alert">{error}</p>}
      {!curve && !error && <EmptyState>Loading the stored equity curve…</EmptyState>}
      {curve && (
        <>
          <LineChart
            labels={labels}
            ariaLabel={`Cumulative return of the strategy${hasBenchmark ? ` and ${curve.benchmark_symbol ?? 'the benchmark'}` : ''}`}
            format={pct}
            baseline={0}
            series={[
              { name: 'Strategy', color: '#4cc9f0', values: curve.points.map(p => (p.strategy_equity - 1) * 100) },
              ...(hasBenchmark ? [{ name: `Benchmark${curve.benchmark_symbol ? ` (${curve.benchmark_symbol})` : ''}`, color: '#f6c177', values: curve.points.map(p => p.benchmark_equity === null ? null : (p.benchmark_equity - 1) * 100) }] : []),
            ]}
          />
          <h3 className="ds-subhead">Drawdown</h3>
          <LineChart
            labels={labels}
            height={150}
            ariaLabel="Strategy drawdown from its previous peak"
            format={pct}
            baseline={0}
            series={[{ name: 'Drawdown', color: '#ff8585', values: curve.points.map(p => p.drawdown * 100) }]}
          />
          <p className="ds-note">
            Read from the run&apos;s hash-verified artifact{curve.downsampled ? ` (sampled to ${curve.points.length} of ${curve.total_points} points)` : ''}. Costs and slippage are included in the strategy line.
          </p>
        </>
      )}
    </Panel>
  );
}

type Outcome = { id: string; symbol: string; forecast_date: string; predicted: number; realised: number };

export function PredictedRealisedPanel({ outcomes }: { outcomes: Outcome[] }) {
  const ordered = [...outcomes].sort((a, b) => a.forecast_date.localeCompare(b.forecast_date));
  return (
    <Panel title="Predicted vs realised">
      {ordered.length < 2 ? (
        <EmptyState>Record at least two matured outcomes to compare predictions with what happened.</EmptyState>
      ) : (
        <LineChart
          labels={ordered.map(item => (new Set(ordered.map(row => row.symbol)).size > 1 ? `${item.forecast_date.slice(5)} ${item.symbol}` : item.forecast_date.slice(5)))}
          ariaLabel="Predicted and realised returns for the latest matured predictions"
          format={value => `${value.toFixed(2)}%`}
          baseline={0}
          series={[
            { name: 'Predicted', color: '#4cc9f0', values: ordered.map(item => item.predicted * 100) },
            { name: 'Realised', color: '#f6c177', values: ordered.map(item => item.realised * 100) },
          ]}
        />
      )}
    </Panel>
  );
}

type FeatureDrift = { psi: number; ks_statistic: number; status: string; reference_mean?: number; current_mean?: number };
type Assessment = { id: string; overall_status: string; feature_results: Record<string, FeatureDrift>; created_at: string };

export function DriftPanel({ token, refreshKey = 0 }: { token: string; refreshKey?: number }) {
  const [latest, setLatest] = useState<Assessment | null | undefined>(undefined);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    apiRequest<Assessment[]>('/feedback/drift-assessments?limit=1', { token })
      .then(rows => { if (live) setLatest(rows[0] ?? null); })
      .catch(err => { if (live) { setLatest(null); setError(err instanceof Error ? err.message : 'Unable to load drift results'); } });
    return () => { live = false; };
  }, [token, refreshKey]);

  const features = latest ? Object.entries(latest.feature_results ?? {}) : [];
  return (
    <Panel title="Feature drift" action={latest ? <Pill status={latest.overall_status} /> : undefined}>
      {error && <p className="error" role="alert">{error}</p>}
      {latest === undefined && !error && <EmptyState>Loading the latest drift assessment…</EmptyState>}
      {latest === null && !error && <EmptyState>No drift assessment yet. Run a drift check with a reference and a current sample.</EmptyState>}
      {features.length > 0 && (
        <>
          <div className="ds-drift-stats">
            <div><small>Max PSI</small><strong>{Math.max(...features.map(([, item]) => item.psi)).toFixed(4)}</strong></div>
            <div><small>Max KS</small><strong>{Math.max(...features.map(([, item]) => item.ks_statistic)).toFixed(4)}</strong></div>
            <div><small>Drifted features</small><strong>{features.filter(([, item]) => item.status === 'DRIFT').length} / {features.length}</strong></div>
            <div><small>Assessed</small><strong>{new Date(latest!.created_at).toLocaleDateString()}</strong></div>
          </div>
          <table className="ds-table">
            <thead><tr><th>Feature</th><th>PSI (0.10 review · 0.25 drift)</th><th className="num">KS</th><th className="num">Reference → current mean</th><th>Status</th></tr></thead>
            <tbody>
              {features.map(([name, item]) => (
                <tr key={name} className={item.status === 'DRIFT' ? 'flag' : ''}>
                  <td>{name}</td>
                  <td><div className="ds-psi" role="meter" aria-label={`${name} PSI`} aria-valuemin={0} aria-valuemax={0.4} aria-valuenow={item.psi}>
                    <i className={item.psi >= 0.25 ? 'bad' : item.psi >= 0.1 ? 'warn' : 'ok'} style={{ width: `${Math.min(100, (item.psi / 0.4) * 100)}%` }} />
                    <b style={{ left: '25%' }} /><b style={{ left: '62.5%' }} /></div><small className="mono">{item.psi.toFixed(4)}</small></td>
                  <td className="num">{item.ks_statistic.toFixed(4)}</td>
                  <td className="num">{item.reference_mean === undefined || item.current_mean === undefined ? '—' : `${item.reference_mean.toFixed(4)} → ${item.current_mean.toFixed(4)}`}</td>
                  <td><Pill status={item.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {latest && <p className="ds-note">PSI below 0.10 is stable, 0.10 to 0.25 needs review, 0.25 or more is drift. It is a screening signal, not a retraining decision.</p>}
    </Panel>
  );
}


export type GuardrailAccount = { max_gross_exposure: number; max_symbol_exposure: number; max_order_notional: string; kill_switch: boolean };
export type GuardrailSummary = {
  equity: string; gross_exposure_ratio: string; kill_switch: boolean;
  positions: Array<{ symbol: string; market_value: string }>;
};

export function RiskGuardrailsPanel({ account, summary }: { account: GuardrailAccount; summary: GuardrailSummary }) {
  const equity = Number(summary.equity);
  const ratio = (value: number) => `${(value * 100).toFixed(1)}%`;
  const concentrations = summary.positions
    .map(position => ({ symbol: position.symbol, share: equity > 0 ? Math.abs(Number(position.market_value)) / equity : 0 }))
    .filter(item => item.share > 0)
    .sort((a, b) => b.share - a.share);
  const halted = summary.kill_switch || account.kill_switch;
  return (
    <Panel title="Risk guardrails" action={<Pill status={halted ? 'REJECTED' : 'OK'}>{halted ? 'Kill switch ON' : 'Trading enabled'}</Pill>}>
      <Meter label="Gross exposure" value={Number(summary.gross_exposure_ratio)} limit={account.max_gross_exposure} format={ratio} />
      {concentrations.length === 0 && <EmptyState>No open positions, so there is no concentration to measure.</EmptyState>}
      {concentrations.slice(0, 5).map(item => (
        <Meter key={item.symbol} label={`${item.symbol} concentration`} value={item.share} limit={account.max_symbol_exposure} format={ratio} />
      ))}
      <p className="ds-note">Limits come from the paper account and are enforced by the deterministic risk checks before any simulated order. Maximum order notional: {Number(account.max_order_notional).toLocaleString()}. No real orders are ever sent.</p>
    </Panel>
  );
}

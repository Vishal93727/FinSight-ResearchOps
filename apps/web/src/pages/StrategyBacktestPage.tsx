import { useEffect, useMemo, useState } from 'react';
import { Activity, AlertTriangle, BarChart3, FlaskConical, RefreshCw, ShieldCheck } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { RunDetail } from '../components/RunDetail';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Backtest Results', 'Comparisons', 'Risk Metrics', 'Strategy Builder'] as const;
type Tab = (typeof TABS)[number];
const BASELINES = [
  { key: 'buy_and_hold', name: 'Buy and hold', text: 'Holds the instrument for the whole window. The reference every other strategy must beat after costs.' },
  { key: 'moving_average_crossover', name: 'Moving average crossover', text: 'Long when a fast moving average is above a slow one. Trend-following; tends to lag turning points.' },
  { key: 'rsi_mean_reversion', name: 'RSI mean reversion', text: 'Buys oversold and exits overbought readings on the RSI. Mean-reverting; weak in strong trends.' },
];

type Experiment = {
  id: string;
  name: string;
  instrument_symbol: string;
  dataset_snapshot_id: string;
  benchmark_snapshot_id?: string | null;
  configuration: Record<string, unknown>;
  configuration_sha256: string;
};
type Comparison = {
  run_id: string;
  run_number: number;
  status: string;
  total_return?: number | null;
  annualized_return?: number | null;
  sharpe_ratio?: number | null;
  max_drawdown?: number | null;
  annualized_volatility?: number | null;
  benchmark_total_return?: number | null;
  information_ratio?: number | null;
  risk_decision?: string | null;
};
type RiskReview = {
  decision: string;
  policy_version: string;
  limits: Record<string, unknown>;
  observed_metrics: Record<string, unknown>;
  breaches: Array<Record<string, unknown>>;
  warnings: Array<Record<string, unknown>>;
  deterministic: boolean;
  override_allowed: boolean;
};
type StrategyResult = {
  experiment: Experiment;
  comparison: Comparison;
};

function percent(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : '—';
}
function number(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(2) : '—';
}
function strategyName(configuration: Record<string, unknown>): string {
  const value = String(configuration.baseline ?? 'baseline');
  return ({
    buy_and_hold: 'Buy and hold',
    moving_average_crossover: 'Moving average crossover',
    rsi_mean_reversion: 'RSI mean reversion',
  } as Record<string, string>)[value] ?? value;
}

export function StrategyBacktestPage({ token, onNavigate }: { token: string; roles?: string[]; onNavigate?: (page: string) => void }) {
  const [results, setResults] = useState<StrategyResult[]>([]);
  const [symbolFilter, setSymbolFilter] = useState('ALL');
  const [strategyFilter, setStrategyFilter] = useState('ALL');
  const [selectedRisk, setSelectedRisk] = useState<RiskReview | null>(null);
  const [selectedRunId, setSelectedRunId] = useState('');
  const [chartRunId, setChartRunId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [tab, setTab] = useState<Tab>('Backtest Results');

  async function refresh() {
    setBusy(true);
    setError('');
    setSelectedRisk(null);
    try {
      const experiments = await apiRequest<Experiment[]>('/experiments', { token });
      const groups = await Promise.all(experiments.map(async experiment => {
        const comparisons = await apiRequest<Comparison[]>(`/experiments/${experiment.id}/runs/comparison`, { token });
        return comparisons
          .filter(item => item.status === 'SUCCEEDED')
          .map(comparison => ({ experiment, comparison }));
      }));
      const flattened = groups.flat().sort((a, b) => {
        const aRun = a.comparison.run_number;
        const bRun = b.comparison.run_number;
        return b.experiment.name.localeCompare(a.experiment.name) || bRun - aRun;
      });
      setResults(flattened);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load backtest results');
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => { void refresh(); }, [token]);

  const symbols = useMemo(() => ['ALL', ...Array.from(new Set(results.map(item => item.experiment.instrument_symbol))).sort()], [results]);
  const strategies = useMemo(() => ['ALL', ...Array.from(new Set(results.map(item => String(item.experiment.configuration.baseline ?? 'baseline')))).sort()], [results]);
  const filtered = useMemo(() => results.filter(item =>
    (symbolFilter === 'ALL' || item.experiment.instrument_symbol === symbolFilter)
    && (strategyFilter === 'ALL' || item.experiment.configuration.baseline === strategyFilter)), [results, symbolFilter, strategyFilter]);

  const chartItem = filtered.find(item => item.comparison.run_id === chartRunId) ?? filtered[0];
  const activeRiskKey = chartItem?.comparison.run_id;
  useEffect(() => { if (tab === 'Risk Metrics' && chartItem && selectedRunId !== chartItem.comparison.run_id) void inspectRisk(chartItem.comparison.run_id, chartItem.experiment.id); }, [tab, activeRiskKey]);

  async function inspectRisk(runId: string, experimentId: string) {
    setSelectedRunId(runId);
    setSelectedRisk(null);
    setError('');
    try {
      const review = await apiRequest<RiskReview>(`/experiments/${experimentId}/runs/${runId}/risk-review`, { token });
      setSelectedRisk(review);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Risk review is not available for this run');
    }
  }

  const runLabel = (item: StrategyResult) => `${item.experiment.instrument_symbol} · ${strategyName(item.experiment.configuration)} · run #${item.comparison.run_number}`;
  const filters = <div className="run-toolbar">
    <label>Instrument<select value={symbolFilter} onChange={event => setSymbolFilter(event.target.value)}>{symbols.map(symbol => <option key={symbol} value={symbol}>{symbol === 'ALL' ? 'All instruments' : symbol}</option>)}</select></label>
    <label>Baseline strategy<select value={strategyFilter} onChange={event => setStrategyFilter(event.target.value)}>{strategies.map(strategy => <option key={strategy} value={strategy}>{strategy === 'ALL' ? 'All baselines' : strategyName({ baseline: strategy })}</option>)}</select></label>
    {tab !== 'Comparisons' && <label>Backtest run<select value={chartItem?.comparison.run_id ?? ''} onChange={event => setChartRunId(event.target.value)}>{filtered.map(item => <option key={item.comparison.run_id} value={item.comparison.run_id}>{runLabel(item)}</option>)}</select></label>}
  </div>;

  return <>
    <PageHeader title={tab === 'Backtest Results' && chartItem ? `Backtest #${chartItem.comparison.run_number} · ${chartItem.experiment.instrument_symbol}` : 'Strategy & Backtest Lab'}
      subtitle="Build and evaluate strategies on pinned, hash-verified historical data."
      action={<div className="ds-actions"><button className="secondary-button" onClick={() => void refresh()} disabled={busy}><RefreshCw size={14} /> Refresh</button><button className="primary-button" onClick={() => onNavigate?.('experiments')}><FlaskConical size={15} /> New backtest</button></div>} />
    {error && <p className="error-banner" role="alert">{error}</p>}
    <Tabs tabs={TABS} active={tab} onChange={setTab} />

    {tab !== 'Strategy Builder' && <section className="ds-kpis" aria-label="Backtest summary">
      <Kpi icon={<BarChart3 size={15} />} label="Completed runs" value={String(results.length)} sub="Successful simulations" />
      <Kpi icon={<Activity size={15} />} label="Strategies" value={String(new Set(results.map(item => item.experiment.configuration.baseline)).size)} sub="Baseline definitions" />
      <Kpi icon={<ShieldCheck size={15} />} label="Risk passes" value={String(results.filter(item => item.comparison.risk_decision === 'PASS').length)} tone="up" sub="Policy outcome, not approval" />
      <Kpi icon={<AlertTriangle size={15} />} label="Review / reject" value={String(results.filter(item => ['REVIEW', 'REJECT'].includes(item.comparison.risk_decision ?? '')).length)} tone="down" sub="Needs interpretation" />
    </section>}

    {tab === 'Backtest Results' && <>
      {filters}
      {chartItem
        ? <RunDetail token={token} experimentId={chartItem.experiment.id} runId={chartItem.comparison.run_id} summary={{
          symbol: chartItem.experiment.instrument_symbol, strategy: strategyName(chartItem.experiment.configuration), runNumber: chartItem.comparison.run_number,
          evaluationMode: String(chartItem.experiment.configuration.evaluation_mode ?? 'holdout'), benchmarkPinned: Boolean(chartItem.experiment.benchmark_snapshot_id),
          configurationSha: chartItem.experiment.configuration_sha256, status: chartItem.comparison.status, riskDecision: chartItem.comparison.risk_decision ?? null,
          totalReturn: chartItem.comparison.total_return, annualizedReturn: chartItem.comparison.annualized_return, sharpe: chartItem.comparison.sharpe_ratio,
          maxDrawdown: chartItem.comparison.max_drawdown, volatility: chartItem.comparison.annualized_volatility, benchmarkReturn: chartItem.comparison.benchmark_total_return,
          informationRatio: chartItem.comparison.information_ratio }} />
        : <EmptyState>{busy ? 'Loading historical backtest results…' : 'No completed backtests match these filters. Create an experiment and queue a run in Experiment Lab.'}</EmptyState>}
    </>}

    {tab === 'Comparisons' && <Panel title="Backtest comparison" action={<span className="tag">{filtered.length} results</span>}>
      <p className="muted small">Compare results only after checking instrument, dataset lineage and test-window comparability.</p>
      {filters}
      <div className="table-scroll"><table className="ds-table"><thead><tr><th>Instrument</th><th>Strategy</th><th>Evaluation</th><th>Run</th><th className="num">Total return</th><th className="num">Annualized</th><th className="num">Benchmark</th><th className="num">Sharpe</th><th className="num">Volatility</th><th className="num">Max DD</th><th className="num">Info ratio</th><th>Risk</th><th>Detail</th></tr></thead><tbody>
        {filtered.map(item => <tr key={item.comparison.run_id}>
          <td>{item.experiment.instrument_symbol}</td><td>{strategyName(item.experiment.configuration)}</td>
          <td>{String(item.experiment.configuration.evaluation_mode ?? 'holdout').replaceAll('_', ' ')}</td><td>#{item.comparison.run_number}</td>
          <td className={`num ${(item.comparison.total_return ?? 0) >= 0 ? 'pos' : 'neg'}`}>{percent(item.comparison.total_return)}</td><td className="num">{percent(item.comparison.annualized_return)}</td>
          <td className="num">{item.experiment.benchmark_snapshot_id ? percent(item.comparison.benchmark_total_return) : 'Not pinned'}</td>
          <td className="num">{number(item.comparison.sharpe_ratio)}</td><td className="num">{percent(item.comparison.annualized_volatility)}</td><td className="num neg">{percent(item.comparison.max_drawdown)}</td><td className="num">{number(item.comparison.information_ratio)}</td>
          <td><Pill status={item.comparison.risk_decision === 'PASS' ? 'PASS' : item.comparison.risk_decision === 'REJECT' ? 'REJECTED' : item.comparison.risk_decision ?? 'PENDING'}>{item.comparison.risk_decision ?? 'Pending'}</Pill></td>
          <td><div className="ds-row-actions"><button className="secondary-button" onClick={() => { setChartRunId(item.comparison.run_id); setTab('Backtest Results'); }}>Open</button><button className="secondary-button" onClick={() => { setChartRunId(item.comparison.run_id); setTab('Risk Metrics'); }}>Risk</button></div></td>
        </tr>)}
      </tbody></table></div>
      {!filtered.length && <EmptyState>{busy ? 'Loading historical backtest results…' : 'No completed backtests match these filters.'}</EmptyState>}
    </Panel>}

    {tab === 'Risk Metrics' && <>
      {filters}
      {!chartItem && <EmptyState>No completed backtest to review yet.</EmptyState>}
      {chartItem && !selectedRisk && !error && <EmptyState>Loading the deterministic risk review…</EmptyState>}
      {selectedRisk && <Panel title="Deterministic risk review" action={<Pill status={selectedRisk.decision === 'PASS' ? 'PASS' : selectedRisk.decision === 'REJECT' ? 'REJECTED' : selectedRisk.decision}>{selectedRisk.decision}</Pill>}>
        <p className="muted small">{chartItem ? runLabel(chartItem) : selectedRunId} · policy {selectedRisk.policy_version}</p>
        <div className="ds-kpis ds-kpis-flat">
          {Object.entries(selectedRisk.observed_metrics ?? {}).filter(([, value]) => typeof value === 'number').slice(0, 8).map(([key, value]) => <Kpi key={key} label={key.replaceAll('_', ' ')} value={typeof value === 'number' ? (key.includes('return') || key.includes('drawdown') || key.includes('volatility') || key.includes('alpha') ? percent(value) : number(value)) : '—'} />)}
        </div>
        <p className="inline-note">Deterministic: {String(selectedRisk.deterministic)} · LLM override allowed: {String(selectedRisk.override_allowed)}</p>
        {selectedRisk.breaches.length + selectedRisk.warnings.length > 0
          ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Finding</th><th>Severity</th><th className="num">Observed</th><th className="num">Limit</th></tr></thead><tbody>
            {[...selectedRisk.breaches, ...selectedRisk.warnings].map((item, index) => <tr key={`${String(item.rule)}-${index}`}><td>{String(item.rule)}</td><td>{String(item.severity)}</td><td className="num">{String(item.observed)}</td><td className="num">{String(item.limit)}</td></tr>)}
          </tbody></table></div>
          : <p className="success-banner">No policy findings were recorded for this run.</p>}
      </Panel>}
    </>}

    {tab === 'Strategy Builder' && <>
      <section className="ds-source-cards" aria-label="Baseline strategies">
        {BASELINES.map(item => <article className="ds-source-card" key={item.key}><i><BarChart3 size={20} /></i><strong>{item.name}</strong><small>{item.text}</small>
          <span className="tag">{results.filter(r => r.experiment.configuration.baseline === item.key).length} completed runs</span></article>)}
      </section>
      <Panel title="Create a backtest">
        <p className="muted">A backtest is an experiment pinned to a dataset snapshot (and optional benchmark), with a baseline strategy, cost assumptions and an evaluation mode. Build one in Experiment Lab, queue a run, and its results appear here automatically.</p>
        <button className="primary-button" onClick={() => onNavigate?.('experiments')}><FlaskConical size={15} /> Open Experiment Lab</button>
      </Panel>
    </>}

    <div className="notice"><ShieldCheck size={18} /><p><strong>Interpret results carefully:</strong> these are historical, research-only simulations. Results can be affected by source quality, corporate actions, survivorship bias, liquidity, market impact and cost assumptions. A risk PASS is not an investment recommendation, model promotion or guarantee of future performance.</p></div>
  </>;
}

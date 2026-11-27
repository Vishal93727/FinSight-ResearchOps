import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Play, RefreshCw, RotateCcw, Search } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { BarChart } from './charts';
import { EmptyState, Kpi, Panel, Pill, Tabs } from './ui';

const TABS = ['Metrics', 'Training Runs', 'Configuration'] as const;
type Tab = (typeof TABS)[number];
const RUN_COLORS = ['#5aa9ff', '#f6c177', '#3fd6a0', '#c792ea', '#ff8585', '#4cc9f0', '#ffd166', '#9ad0ff'];

type Snapshot = { id: string; instrument_symbol: string; status: string; storage_format: string; start_date: string; end_date: string };
type FeatureSet = { id: string; feature_key: string; version: number; source_snapshot_id: string };
type Job = { id: string; task_name: string; status: string; result: Record<string, unknown> | null; error_message: string | null; created_at?: string };
type RLEvaluation = { id: string; algorithm: string; status: string; metrics: Record<string, unknown>; configuration: Record<string, unknown>; configuration_sha256: string; artifact_uri: string | null; artifact_sha256?: string | null; out_of_sample: boolean; dataset_snapshot_id: string; feature_set_version_id: string; created_at?: string };

function metric(value: unknown, digits = 3): string {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : '—';
}

export function RLEvaluationPanel({ token, roles }: { token: string; roles: string[] }) {
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [features, setFeatures] = useState<FeatureSet[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [evaluations, setEvaluations] = useState<RLEvaluation[]>([]);
  const [snapshotId, setSnapshotId] = useState('');
  const [featureId, setFeatureId] = useState('');
  const [algorithm, setAlgorithm] = useState<'PPO' | 'SAC'>('PPO');
  const [timesteps, setTimesteps] = useState('20000');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [comparison, setComparison] = useState<RLEvaluation[]>([]);
  const [tab, setTab] = useState<Tab>('Metrics');
  const [runSearch, setRunSearch] = useState('');
  const [deselected, setDeselected] = useState<Set<string>>(new Set());
  const canTrain = roles.includes('ADMIN') || roles.includes('QUANT_RESEARCHER');
  const availableSnapshots = useMemo(
    () => snapshots.filter(item => item.status === 'READY' && item.storage_format.toLowerCase() === 'parquet'),
    [snapshots],
  );
  const selectedFeatures = useMemo(
    () => features.filter(item => item.source_snapshot_id === snapshotId),
    [features, snapshotId],
  );
  const queuedCount = jobs.filter(job => ['QUEUED', 'RUNNING', 'QUEUE_FAILED'].includes(job.status)).length;
  const succeededCount = evaluations.filter(item => item.status === 'SUCCEEDED' && item.out_of_sample).length;

  const runs = useMemo(() => [...evaluations].sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? '')), [evaluations]);
  const visibleRuns = runs.filter(item => !runSearch.trim() || `${item.algorithm} ${item.id}`.toLowerCase().includes(runSearch.trim().toLowerCase()));
  const colorOf = (id: string) => RUN_COLORS[Math.max(0, runs.findIndex(item => item.id === id)) % RUN_COLORS.length];
  const selectedRuns = runs.filter(item => item.status === 'SUCCEEDED' && !deselected.has(item.id)).slice(0, 12);
  const toggleRun = (id: string) => setDeselected(prev => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const runName = (item: RLEvaluation) => `${item.algorithm}·${item.id.slice(0, 4)}`;
  const chartMetrics: Array<{ key: string; title: string; digits: number }> = [
    { key: 'total_return', title: 'eval/total_return', digits: 3 }, { key: 'sharpe_ratio', title: 'eval/sharpe_ratio', digits: 2 },
    { key: 'max_drawdown', title: 'eval/max_drawdown', digits: 3 }, { key: 'annualized_volatility', title: 'eval/annualized_volatility', digits: 3 },
  ];

  async function refresh() {
    setBusy(true);
    setError('');
    try {
      const [nextSnapshots, nextFeatures, nextJobs, nextEvaluations] = await Promise.all([
        apiRequest<Snapshot[]>('/data/snapshots', { token }),
        apiRequest<FeatureSet[]>('/features/versions', { token }),
        apiRequest<Job[]>('/jobs?limit=100', { token }),
        apiRequest<RLEvaluation[]>('/rl/evaluations', { token }),
      ]);
      setSnapshots(nextSnapshots);
      setFeatures(nextFeatures);
      setJobs(nextJobs.filter(job => job.task_name === 'rl.evaluate'));
      setEvaluations(nextEvaluations);
      if (!snapshotId) {
        const first = nextSnapshots.find(item => item.status === 'READY' && item.storage_format.toLowerCase() === 'parquet');
        if (first) setSnapshotId(first.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load RL workspace');
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15000);
    return () => window.clearInterval(timer);
  }, [token]);

  useEffect(() => {
    if (selectedFeatures.length && !selectedFeatures.some(item => item.id === featureId)) {
      setFeatureId(selectedFeatures[0].id);
    } else if (!selectedFeatures.length && featureId) {
      setFeatureId('');
    }
  }, [selectedFeatures, featureId]);

  useEffect(() => {
    setComparison([]);
  }, [snapshotId, featureId]);

  async function queueTraining() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const job = await apiRequest<Job>('/rl/evaluations/jobs', {
        token,
        method: 'POST',
        body: JSON.stringify({
          idempotency_key: `rl-${crypto.randomUUID()}`,
          dataset_snapshot_id: snapshotId,
          feature_set_version_id: featureId,
          algorithm,
          price_column: 'close',
          date_column: 'date',
          seed: 42,
          total_timesteps: Number(timesteps),
          train_fraction: 0.70,
          fee_bps: 5,
          slippage_bps: 5,
        }),
      });
      setNotice(`Queued ${algorithm} training job ${job.id}. A configured Redis/Celery worker and the optional RL dependencies are required to execute it.`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not queue RL training');
    } finally {
      setBusy(false);
    }
  }

  async function retry(job: Job) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const updated = await apiRequest<Job>(`/jobs/${job.id}/retry`, { token, method: 'POST' });
      setNotice(`RL evaluation job ${updated.id} was returned to the queue.`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not retry RL job');
    } finally {
      setBusy(false);
    }
  }

  async function compare() {
    setBusy(true);
    setError('');
    try {
      const rows = await apiRequest<RLEvaluation[]>(
        `/rl/evaluations/comparison?dataset_snapshot_id=${encodeURIComponent(snapshotId)}&feature_set_version_id=${encodeURIComponent(featureId)}`,
        { token },
      );
      setComparison(rows);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to compare RL evaluations');
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div className="ds-actions ds-rl-actions"><button className="secondary-button" onClick={() => void refresh()} disabled={busy}><RefreshCw size={13} /> Refresh</button></div>
    {error && <p className="error-banner" role="alert">{error}</p>}
    {notice && <p className="success-banner">{notice}</p>}
    <section className="ds-kpis" aria-label="RL lab summary">
      <Kpi label="READY Parquet snapshots" value={String(availableSnapshots.length)} sub="Eligible RL datasets" />
      <Kpi label="Queued / running jobs" value={String(queuedCount)} sub="Includes queue failures" />
      <Kpi label="OOS evaluations" value={String(succeededCount)} sub="Successfully completed" />
      <Kpi label="Algorithms" value="PPO · SAC" sub="Stable-Baselines3" />
    </section>
    <Tabs tabs={TABS} active={tab} onChange={setTab} />

    {tab === 'Metrics' && <div className="ds-runs-layout">
      <aside className="ds-panel ds-runs-side" aria-label="Runs">
        <header><h2>Runs</h2><span className="tag">{selectedRuns.length}/{runs.length}</span></header>
        <label className="ds-search"><Search size={14} aria-hidden="true" /><input value={runSearch} onChange={e => setRunSearch(e.target.value)} placeholder="Search runs…" aria-label="Search runs" /></label>
        <button type="button" className="ds-runs-all" onClick={() => setDeselected(deselected.size ? new Set() : new Set(runs.map(item => item.id)))}>{deselected.size ? 'Select all' : 'Deselect all'}</button>
        <ul>{visibleRuns.map(item => { const on = item.status === 'SUCCEEDED' && !deselected.has(item.id); return <li key={item.id}>
          <button type="button" className={`ds-run-item${on ? ' on' : ''}`} aria-pressed={on} onClick={() => toggleRun(item.id)}>
            <i className="ds-run-dot" style={{ borderColor: colorOf(item.id), background: on ? colorOf(item.id) : 'transparent' }} />
            <span><strong>{item.algorithm}-{item.id.slice(0, 6)}</strong><small>{item.out_of_sample ? 'out-of-sample' : 'in-sample'} · {item.created_at ? new Date(item.created_at).toLocaleDateString() : '—'}</small></span>
            <Pill status={item.status}>{item.status === 'SUCCEEDED' ? 'ok' : item.status.toLowerCase()}</Pill>
          </button></li>; })}</ul>
        {!runs.length && <EmptyState>No evaluations yet.</EmptyState>}
      </aside>
      <div className="ds-runs-main">
        {selectedRuns.length === 0 && <EmptyState>{runs.length ? 'Select one or more successful runs to plot their metrics.' : 'No completed RL evaluation yet. Queue PPO or SAC training from the Configuration tab.'}</EmptyState>}
        {selectedRuns.length > 0 && <div className="ds-metric-grid">{chartMetrics.map(m => <section className="ds-panel ds-metric-chart" key={m.key}>
          <header><h2 className="mono">{m.title}</h2></header>
          <BarChart labels={selectedRuns.map(runName)} values={selectedRuns.map(item => Number(item.metrics[m.key]) || 0)} width={340} height={200} format={v => v.toFixed(m.digits)} ariaLabel={`${m.title} per selected run`} />
        </section>)}</div>}
        {selectedRuns.length > 0 && <Panel title="Selected runs">
          <div className="table-scroll"><table className="ds-table"><thead><tr><th>Run</th><th className="num">Return</th><th className="num">Sharpe</th><th className="num">Max DD</th><th className="num">Volatility</th><th className="num">Test bars</th><th>Artifact SHA</th></tr></thead>
            <tbody>{selectedRuns.map(item => <tr key={item.id}><td><span className="ds-run-dot" style={{ background: colorOf(item.id) }} /> {item.algorithm} <span className="mono">{item.id.slice(0, 8)}</span></td>
              <td className="num">{metric(item.metrics.total_return, 4)}</td><td className="num">{metric(item.metrics.sharpe_ratio)}</td><td className="num">{metric(item.metrics.max_drawdown, 4)}</td><td className="num">{metric(item.metrics.annualized_volatility, 4)}</td>
              <td className="num">{String(item.metrics.test_observations ?? item.metrics.observations ?? '—')}</td><td className="mono">{item.artifact_sha256?.slice(0, 12) ?? '—'}</td></tr>)}</tbody></table></div>
          <p className="ds-note">Only final out-of-sample metrics are stored per run; per-step training curves are not persisted.</p>
        </Panel>}
      </div>
    </div>}

    {tab === 'Training Runs' && <Panel title="Training jobs" action={<span className="tag">{jobs.length} jobs</span>}>
      <p className="muted small">Queue dispatch, worker state and retry after Redis/Celery outages.</p>
      <div className="table-scroll"><table className="ds-table"><thead><tr><th>Job ID</th><th>Status</th><th>Evaluation</th><th>Created</th><th>Action</th></tr></thead>
        <tbody>{jobs.map(job => <tr key={job.id}><td className="mono">{job.id.slice(0, 12)}</td><td><Pill status={job.status} /></td><td className="mono">{String(job.result?.rl_evaluation_id ?? '—')}</td>
          <td>{job.created_at ? new Date(job.created_at).toLocaleString() : '—'}</td>
          <td>{job.status === 'QUEUE_FAILED' && canTrain ? <button className="secondary-button" disabled={busy} onClick={() => void retry(job)}><RotateCcw size={12} /> Retry</button> : '—'}</td></tr>)}</tbody></table></div>
      {!jobs.length && <EmptyState>No PPO/SAC training jobs have been queued.</EmptyState>}
    </Panel>}

    {tab === 'Configuration' && <>
      <Panel title="PPO / SAC out-of-sample lab">
        <p className="muted small">Chronological train/test split, bounded long-only allocation, trading costs and deterministic evaluation.</p>
        <div className="experiment-form rl-form">
          <label>READY Parquet snapshot<select value={snapshotId} onChange={event => setSnapshotId(event.target.value)}><option value="">Select snapshot</option>{availableSnapshots.map(item => <option key={item.id} value={item.id}>{item.instrument_symbol} · {item.start_date} to {item.end_date}</option>)}</select></label>
          <label>Feature-set version<select value={featureId} onChange={event => setFeatureId(event.target.value)}><option value="">Select feature set</option>{selectedFeatures.map(item => <option key={item.id} value={item.id}>{item.feature_key} v{item.version}</option>)}</select></label>
          <label>Algorithm<select value={algorithm} onChange={event => setAlgorithm(event.target.value as 'PPO' | 'SAC')}><option value="PPO">PPO</option><option value="SAC">SAC</option></select></label>
          <label>Training timesteps<input type="number" min="5000" max="2000000" step="1000" value={timesteps} onChange={event => setTimesteps(event.target.value)} /></label>
          {canTrain
            ? <button className="primary-button" disabled={busy || !snapshotId || !featureId || !Number.isInteger(Number(timesteps)) || Number(timesteps) < 5000 || Number(timesteps) > 2000000} onClick={() => void queueTraining()}><Play size={13} /> Start training ({algorithm})</button>
            : <p className="inline-note"><AlertTriangle size={14} /> You have read-only access. Quant Researcher or Admin is required to queue training.</p>}
          <button className="secondary-button" disabled={busy || !snapshotId || !featureId} onClick={() => void compare()}>Compare PPO vs SAC</button>
        </div>
        {!availableSnapshots.length && <EmptyState>No READY Parquet snapshot is available. Ingest a historical market-data snapshot and create a feature-set version first.</EmptyState>}
      </Panel>
      {comparison.length > 0 && <Panel title="Same-lineage algorithm comparison" action={<span className="tag">{comparison.length} runs</span>}>
        <p className="muted small">Only successful out-of-sample runs with this exact snapshot and feature-set version are included.</p>
        <div className="table-scroll"><table className="ds-table"><thead><tr><th>Algorithm</th><th className="num">Return</th><th className="num">Sharpe</th><th className="num">Drawdown</th><th className="num">Volatility</th><th className="num">Test observations</th><th>Run ID</th></tr></thead>
          <tbody>{comparison.map(item => <tr key={item.id}><td>{item.algorithm}</td><td className="num">{metric(item.metrics.total_return, 4)}</td><td className="num">{metric(item.metrics.sharpe_ratio)}</td><td className="num">{metric(item.metrics.max_drawdown, 4)}</td><td className="num">{metric(item.metrics.annualized_volatility, 4)}</td><td className="num">{String(item.metrics.test_observations ?? item.metrics.observations ?? '—')}</td><td className="mono">{item.id.slice(0, 12)}</td></tr>)}</tbody></table></div>
      </Panel>}
    </>}

    <p className="inline-note"><AlertTriangle size={14} /> The action space is long-only and bounded to 0–100% exposure. RL outputs are research artifacts only; they cannot submit orders directly or bypass model governance.</p>
  </>;
}

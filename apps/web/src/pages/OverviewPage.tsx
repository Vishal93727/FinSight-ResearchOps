import { useEffect, useState } from 'react';
import { Activity, Database, FlaskConical, ShieldCheck, Sparkles, TrendingUp } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { EquityCurvePanel } from '../components/panels';
import { EmptyState, Kpi, Panel, Pill } from '../components/ui';

type Instrument = { symbol: string; name: string; exchange: string };
type Provider = { key: string; display_name: string; provider_type: string };
type ExperimentLite = { id: string; name: string; instrument_symbol: string };
type RunLite = { run_id: string; run_number: number; status: string };
type LatestRun = { experimentId: string; runId: string; label: string };
type Snapshot = { id: string; instrument_symbol: string; row_count: number; created_at: string; sha256: string };
type Job = { id: string; task_name: string; status: string; error_message: string | null; created_at: string };
type PaperAccount = { id: string; name: string; initial_cash: string };
type PaperSummary = { equity: string };

const pretty = (value: string) => value.replace(/[._]/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
function ago(iso: string): string {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}
function greeting(): string {
  const hour = new Date().getHours();
  return hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
}

/** Run a request whose failure should leave the rest of the overview intact (the endpoint may be role-restricted). */
async function optional<T>(request: Promise<T>): Promise<T | null> {
  try { return await request; } catch { return null; }
}

export function OverviewPage({ token, userName, onNavigate }: { token: string; userName: string; onNavigate: (page: string) => void }) {
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState('');
  const [reportCount, setReportCount] = useState<number | null>(null);
  const [documentCount, setDocumentCount] = useState<number | null>(null);
  const [experimentCount, setExperimentCount] = useState<number | null>(null);
  const [modelCount, setModelCount] = useState<number | null>(null);
  const [paperReturn, setPaperReturn] = useState<number | null>(null);
  const [latestRun, setLatestRun] = useState<LatestRun | null>(null);

  useEffect(() => {
    let live = true;
    (async () => {
      const [reports, documents, experiments, models, accounts, recentJobs] = await Promise.all([
        optional(apiRequest<unknown[]>('/research/reports', { token })),
        optional(apiRequest<unknown[]>('/documents', { token })),
        optional(apiRequest<ExperimentLite[]>('/experiments', { token })),
        optional(apiRequest<unknown[]>('/governance/models', { token })),
        optional(apiRequest<PaperAccount[]>('/execution/accounts', { token })),
        optional(apiRequest<Job[]>('/jobs?limit=6', { token })),
      ]);
      if (!live) return;
      setReportCount(reports?.length ?? null);
      setDocumentCount(documents?.length ?? null);
      setExperimentCount(experiments?.length ?? null);
      setModelCount(models?.length ?? null);
      setJobs(recentJobs ?? []);
      const account = accounts?.[0];
      if (account) {
        const summary = await optional(apiRequest<PaperSummary>(`/execution/accounts/${account.id}/summary`, { token }));
        const initial = Number(account.initial_cash);
        if (live && summary && initial > 0) setPaperReturn((Number(summary.equity) / initial - 1) * 100);
      }
      for (const experiment of (experiments ?? []).slice(0, 6)) {
        const runs = await optional(apiRequest<RunLite[]>(`/experiments/${experiment.id}/runs/comparison`, { token }));
        const done = runs?.filter(run => run.status === 'SUCCEEDED').sort((a, b) => b.run_number - a.run_number)[0];
        if (done) { if (live) setLatestRun({ experimentId: experiment.id, runId: done.run_id, label: `${experiment.instrument_symbol} · ${experiment.name} · run #${done.run_number}` }); break; }
      }
    })();
    return () => { live = false; };
  }, [token]);

  useEffect(() => {
    let live = true;
    Promise.all([
      apiRequest<Instrument[]>('/instruments', { token }),
      apiRequest<Provider[]>('/providers', { token }),
      apiRequest<Snapshot[]>('/data/snapshots', { token }),
    ]).then(([i, p, s]) => { if (live) { setInstruments(i); setProviders(p); setSnapshots(s); } })
      .catch(err => { if (live) setError(err instanceof Error ? err.message : 'Unable to load overview'); });
    return () => { live = false; };
  }, [token]);

  const first = userName.split(' ')[0] || userName;
  const show = (value: number | null) => (value === null ? '—' : String(value));
  return <>
    <div className="ds-page-header">
      <div><h1>{greeting()}, {first}! <span aria-hidden="true">👋</span></h1><p>Here&apos;s what&apos;s happening with your research platform today.</p></div>
    </div>
    {error && <p className="error-banner">{error}. The API may be running before migrations or seed data are available.</p>}
    <section className="ds-kpis" aria-label="Platform summary">
      <Kpi icon={<Sparkles size={15} />} label="Research reports" value={show(reportCount)} sub={documentCount === null ? undefined : `${documentCount} source documents`} />
      <Kpi icon={<FlaskConical size={15} />} label="Experiments" value={show(experimentCount)} sub={`${instruments.length} tracked instruments`} />
      <Kpi icon={<Database size={15} />} label="Data snapshots" value={String(snapshots.length)} sub="Immutable, hash-verified" />
      <Kpi icon={<ShieldCheck size={15} />} label="Model versions" value={show(modelCount)} sub="Governed registry" />
      <Kpi icon={<TrendingUp size={15} />} label="Paper portfolio return" value={paperReturn === null ? '—' : `${paperReturn >= 0 ? '+' : ''}${paperReturn.toFixed(2)}%`} tone={paperReturn === null ? 'neutral' : paperReturn >= 0 ? 'up' : 'down'} sub={paperReturn === null ? 'No paper account yet' : 'Simulated, after costs'} />
    </section>
    <section className="ds-grid-2">
      {latestRun
        ? <EquityCurvePanel token={token} experimentId={latestRun.experimentId} runId={latestRun.runId} title={`Performance trend · ${latestRun.label}`} />
        : <Panel title="Performance trend"><EmptyState>No completed backtest yet. Create an experiment in Experiment Lab and queue a run; its equity curve will appear here.</EmptyState></Panel>}
      <Panel title="Recent activity" action={<button type="button" className="ds-link" onClick={() => onNavigate('admin')}>View all</button>}>
        {jobs.length
          ? <ul className="ds-activity">{jobs.map(job => (
            <li key={job.id}><span className="ds-dot" /><div><strong>{pretty(job.task_name)}</strong><time>{ago(job.created_at)}{job.error_message ? ` · ${job.error_message}` : ''}</time></div><Pill status={job.status} /></li>
          ))}</ul>
          : snapshots.length
            ? <ul className="ds-activity">{snapshots.slice(0, 6).map(item => <li key={item.id}><span className="ds-dot" /><div><strong>{item.instrument_symbol} snapshot stored</strong><time>{ago(item.created_at)} · {item.row_count} rows</time></div></li>)}</ul>
            : <EmptyState>Nothing has run yet. Ingest data or queue an experiment to see activity here.</EmptyState>}
      </Panel>
    </section>
    <section className="ds-grid-2 ds-grid-2-even">
      <Panel title="Data snapshots" action={<span className="tag">Latest 8</span>}>
        {snapshots.length
          ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Instrument</th><th className="num">Rows</th><th>Created</th><th>SHA-256</th></tr></thead><tbody>{snapshots.slice(0, 8).map(s => <tr key={s.id}><td>{s.instrument_symbol}</td><td className="num">{s.row_count}</td><td>{new Date(s.created_at).toLocaleString()}</td><td className="mono">{s.sha256.slice(0, 12)}…</td></tr>)}</tbody></table></div>
          : <EmptyState>No market-data snapshots have been ingested yet. Use the Research Workspace to upload OHLCV data.</EmptyState>}
      </Panel>
      <Panel title="Data providers" action={<span className="tag">Enabled</span>}>
        {providers.length
          ? providers.map(p => <div className="list-row" key={p.key}><div className="provider-icon"><Activity size={16} /></div><div><strong>{p.display_name}</strong><small>{p.provider_type.replace('_', ' ')}</small></div><span className="tiny-status">Active</span></div>)
          : <EmptyState>Provider records appear after the initial database migration.</EmptyState>}
      </Panel>
    </section>
    <div className="notice"><ShieldCheck size={18} /><p><strong>Product boundary:</strong> FinSight is a research and paper-simulation platform. It does not provide investment advice or execute real-money trades.</p></div>
  </>;
}

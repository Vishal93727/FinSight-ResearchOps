import { useEffect, useState, type FormEvent } from 'react';
import { Activity, RefreshCw, ShieldCheck, Users } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Users', 'System Health', 'Jobs', 'Settings'] as const;
type Tab = (typeof TABS)[number];
type JobRow = { id: string; task_name: string; status: string; error_message: string | null; created_at: string; completed_at: string | null };

type Role = { key: string; name: string };
type Me = { id: string; email: string; full_name: string; roles: Role[] };
type UserSummary = { id: string; email: string; full_name: string; roles: Role[]; is_active: boolean };
type UserList = { users: UserSummary[]; total: number };
type Instrument = { id: string; symbol: string; name: string; exchange: string; asset_type: string };
type OperationsSummary = { generated_at: string; environment: string; services: Record<string, string>; worker_names: string[]; stale_job_count: number; recent_failures: { id: string; task_name: string; status: string; created_at: string; completed_at: string | null; failure_recorded: boolean }[]; jobs: Record<string, number>; experiment_runs: Record<string, number>; paper_execution: { accounts: number; kill_switch_enabled_accounts: number; orders_by_status: Record<string, number> }; governance: { model_versions_by_state: Record<string, number> }; feedback: { realised_outcomes: number; open_drift_assessments: number; proposed_research_suggestions: number }; notes: string[] };
const ROLE_OPTIONS = ['ADMIN', 'RESEARCH_ANALYST', 'QUANT_RESEARCHER', 'RISK_REVIEWER', 'PORTFOLIO_ANALYST', 'READ_ONLY_VIEWER'];

export function AdminPage({ token }: { token: string }) {
  const [me, setMe] = useState<Me | null>(null);
  const [users, setUsers] = useState<UserSummary[]>([]);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [newSymbol, setNewSymbol] = useState('');
  const [newName, setNewName] = useState('');
  const [newExchange, setNewExchange] = useState('NASDAQ');
  const [newAssetType, setNewAssetType] = useState<'EQUITY' | 'ETF'>('EQUITY');
  const [selectedRoles, setSelectedRoles] = useState<Record<string, string[]>>({});
  const [health, setHealth] = useState<string>('Checking…');
  const [operations, setOperations] = useState<OperationsSummary | null>(null);
  const [recovery, setRecovery] = useState<{ mode: string; candidate_count: number; candidates?: { id: string; task_name: string; status: string }[]; results?: { job_id: string; status: string }[]; warning: string } | null>(null);
  const [recoveryBusy, setRecoveryBusy] = useState(false);
  const [operationsBusy, setOperationsBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busyUser, setBusyUser] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>('System Health');
  const [jobs, setJobs] = useState<JobRow[]>([]);

  useEffect(() => {
    let live = true;
    apiRequest<Me>('/auth/me', { token }).then(async identity => {
      if (!live) return;
      setMe(identity);
      const catalogue = await apiRequest<Instrument[]>('/instruments', { token });
      if (live) setInstruments(catalogue);
      if (identity.roles.some(role => ['ADMIN', 'RISK_REVIEWER', 'PORTFOLIO_ANALYST', 'READ_ONLY_VIEWER'].includes(role.key))) {
        const summary = await apiRequest<OperationsSummary>('/operations/summary', { token });
        if (live) setOperations(summary);
      }
      if (identity.roles.some(role => role.key === 'ADMIN')) {
        const result = await apiRequest<UserList>('/users', { token });
        if (live) {
          setUsers(result.users);
          setSelectedRoles(Object.fromEntries(result.users.map(user => [user.id, user.roles.map(role => role.key)])));
        }
      }
    }).catch(err => { if (live) setError(err instanceof Error ? err.message : 'Unable to load identity'); });
    apiRequest<{ status: string }>('/health/ready').then(() => { if (live) setHealth('Ready'); })
      .catch(() => { if (live) setHealth('Dependencies not ready'); });
    return () => { live = false; };
  }, [token]);

  useEffect(() => {
    if (tab !== 'Jobs') return;
    let live = true;
    apiRequest<JobRow[]>('/jobs?limit=25', { token }).then(rows => { if (live) setJobs(rows); }).catch(err => { if (live) setError(err instanceof Error ? err.message : 'Unable to load jobs'); });
    return () => { live = false; };
  }, [tab, token]);

  async function createInstrument(event: FormEvent) {
    event.preventDefault(); setError(''); setNotice('');
    try {
      const created = await apiRequest<Instrument>('/instruments', {
        method: 'POST', token,
        body: JSON.stringify({ symbol: newSymbol.trim().toUpperCase(), name: newName.trim(), exchange: newExchange, asset_type: newAssetType, currency: 'USD' }),
      });
      setInstruments(current => [...current, created].sort((a, b) => a.symbol.localeCompare(b.symbol)));
      setNewSymbol(''); setNewName('');
      setNotice(`Added ${created.symbol} to the instrument catalogue.`);
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to create instrument'); }
  }



  async function refreshOperations() {
    setOperationsBusy(true); setError('');
    try {
      const summary = await apiRequest<OperationsSummary>('/operations/summary', { token });
      setOperations(summary);
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to refresh operations summary'); }
    finally { setOperationsBusy(false); }
  }

  async function recoverStaleJobs(confirmRequeue: boolean) {
    setRecoveryBusy(true); setError(''); setNotice('');
    try {
      const result = await apiRequest<typeof recovery>('/operations/recover-stale-jobs', {
        method: 'POST', token, body: JSON.stringify({ stale_after_minutes: 30, limit: 50, confirm_requeue: confirmRequeue }),
      });
      setRecovery(result);
      if (confirmRequeue) setNotice('Recovery dispatch submitted. Check the job list and worker logs to confirm completion.');
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to inspect/requeue stale jobs'); }
    finally { setRecoveryBusy(false); }
  }

  async function saveRoles(userId: string) {
    setBusyUser(userId); setError(''); setNotice('');
    try {
      const updated = await apiRequest<UserSummary>(`/users/${userId}/roles`, {
        method: 'PATCH', token, body: JSON.stringify({ role_keys: selectedRoles[userId] ?? [] }),
      });
      setUsers(current => current.map(user => user.id === userId ? updated : user));
      setNotice(`Updated roles for ${updated.email}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to update roles');
    } finally { setBusyUser(null); }
  }

  const isAdmin = Boolean(me?.roles.some(role => role.key === 'ADMIN'));
  const canCatalogue = Boolean(me?.roles.some(role => ['ADMIN', 'QUANT_RESEARCHER'].includes(role.key)));
  const svc = (value: string | undefined) => (value ?? 'unknown').toUpperCase();
  const svcTone = (value: string | undefined) => ['OK', 'READY', 'ONLINE', 'HEALTHY'].includes(svc(value)) ? 'OK' : svc(value);
  const tools = [['Prometheus', 'http://localhost:9090'], ['Grafana', 'http://localhost:3000'], ['API metrics', '/metrics'], ['OpenAPI docs', '/docs']];

  return <>
    <PageHeader title="Operations & Administration" subtitle="Identity, runtime health, job queues and platform settings."
      action={<button className="secondary-button" disabled={operationsBusy} onClick={() => void refreshOperations()}><RefreshCw size={14} /> {operationsBusy ? 'Refreshing…' : 'Refresh'}</button>} />
    {error && <p className="error-banner" role="alert">{error}</p>}
    {notice && <p className="success-banner">{notice}</p>}
    <section className="ds-kpis" aria-label="Platform summary">
      <Kpi icon={<Users size={15} />} label="Signed in as" value={me?.full_name ?? '…'} sub={me?.roles.map(role => role.name).join(', ') || 'Loading account'} />
      <Kpi icon={<Activity size={15} />} label="API readiness" value={health} tone={health === 'Ready' ? 'up' : 'down'} sub="Database and Redis respond" />
      <Kpi icon={<Activity size={15} />} label="Stale jobs" value={String(operations?.stale_job_count ?? '—')} tone={operations?.stale_job_count ? 'down' : 'neutral'} sub="Queued/running 30+ minutes" />
      <Kpi icon={<ShieldCheck size={15} />} label="Open drift reviews" value={String(operations?.feedback.open_drift_assessments ?? '—')} sub="Feature monitoring flags" />
    </section>
    <Tabs tabs={TABS} active={tab} onChange={setTab} />

    {tab === 'Users' && <>
      {isAdmin ? <Panel title="User & role management" action={<span className="tag">{users.length} accounts</span>}>
        <p className="muted small">Choose one or more roles for each account. Access rules are applied by the backend, not only by this interface.</p>
        {users.map(user => <div className="admin-user-row" key={user.id}><div className="admin-user-identity"><strong>{user.full_name}</strong><small>{user.email}</small></div>
          <select multiple value={selectedRoles[user.id] ?? []} onChange={event => setSelectedRoles(current => ({ ...current, [user.id]: Array.from(event.target.selectedOptions, option => option.value) }))}>{ROLE_OPTIONS.map(role => <option key={role} value={role}>{role.replaceAll('_', ' ')}</option>)}</select>
          <button className="secondary-button" disabled={busyUser === user.id || !(selectedRoles[user.id]?.length)} onClick={() => saveRoles(user.id)}>{busyUser === user.id ? 'Saving…' : 'Save roles'}</button></div>)}
        {!users.length && <EmptyState>No user accounts found.</EmptyState>}
      </Panel> : <Panel title="Your account">
        {me ? <><strong>{me.full_name}</strong><p className="muted">{me.email}</p><div className="role-list">{me.roles.map(role => <span className="tag" key={role.key}>{role.name}</span>)}</div></> : <p className="muted">Loading account…</p>}
        <p className="inline-note">User and role management is available to Administrators.</p>
      </Panel>}
      <Panel title="Instrument catalogue" action={<span className="tag">US equities & ETFs</span>}>
        {instruments.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Symbol</th><th>Company / Fund</th><th>Exchange</th><th>Type</th></tr></thead><tbody>{instruments.map(item => <tr key={item.id}><td><strong>{item.symbol}</strong></td><td>{item.name}</td><td>{item.exchange}</td><td>{item.asset_type}</td></tr>)}</tbody></table></div> : <EmptyState>No instruments in the catalogue yet.</EmptyState>}
        {canCatalogue && <form className="catalogue-form" onSubmit={createInstrument}>
          <label>Symbol<input required value={newSymbol} onChange={event => setNewSymbol(event.target.value)} placeholder="MSFT" /></label>
          <label>Company / fund name<input required value={newName} onChange={event => setNewName(event.target.value)} placeholder="Microsoft Corporation" /></label>
          <label>Exchange<input required value={newExchange} onChange={event => setNewExchange(event.target.value)} /></label>
          <label>Asset type<select value={newAssetType} onChange={event => setNewAssetType(event.target.value as 'EQUITY' | 'ETF')}><option value="EQUITY">Equity</option><option value="ETF">ETF</option></select></label>
          <button className="primary-button" disabled={!newSymbol.trim() || !newName.trim()}>Add instrument</button>
        </form>}
      </Panel>
    </>}

    {tab === 'System Health' && (operations ? <>
      <Panel title="Services" action={<span className="tag">{operations.environment} environment</span>}>
        <div className="table-scroll"><table className="ds-table"><thead><tr><th>Service</th><th>Status</th><th>Detail</th></tr></thead><tbody>
          <tr><td>Database</td><td><Pill status={svcTone(operations.services.database)}>{operations.services.database}</Pill></td><td>Primary datastore</td></tr>
          <tr><td>Redis</td><td><Pill status={svcTone(operations.services.redis)}>{operations.services.redis}</Pill></td><td>Queue dependency</td></tr>
          <tr><td>Celery worker</td><td><Pill status={svcTone(operations.services.worker)}>{operations.services.worker ?? 'unknown'}</Pill></td><td>{operations.worker_names?.length ? operations.worker_names.join(', ') : 'No responding worker detected'}</td></tr>
        </tbody></table></div>
      </Panel>
      <div className="ds-grid-even">
        <Panel title="Platform activity">
          {[['Paper accounts', operations.paper_execution.accounts], ['Kill switches active', operations.paper_execution.kill_switch_enabled_accounts], ['Realised outcomes', operations.feedback.realised_outcomes], ['Proposed suggestions', operations.feedback.proposed_research_suggestions],
            ...Object.entries(operations.governance.model_versions_by_state).map(([k, v]) => [`Models · ${k}`, v]),
            ...Object.entries(operations.experiment_runs).map(([k, v]) => [`Runs · ${k}`, v]),
            ...Object.entries(operations.paper_execution.orders_by_status).map(([k, v]) => [`Paper orders · ${k}`, v])].map(([label, count]) => <div className="list-row" key={String(label)}><strong>{label}</strong><span className="tiny-status">{count}</span></div>)}
        </Panel>
        <Panel title="Recent failed jobs">
          {operations.recent_failures?.length ? operations.recent_failures.map(job => <div className="list-row" key={job.id}><span className="mono">{job.id.slice(0, 8)} · {job.task_name}</span><Pill status={job.status} /></div>) : <EmptyState>No recent job failures.</EmptyState>}
        </Panel>
      </div>
      {operations.notes?.length > 0 && <p className="inline-note">{operations.notes.join(' ')}</p>}
    </> : <EmptyState>Operations health is visible to Administrators, Risk Reviewers, Portfolio Analysts and Viewers.</EmptyState>)}

    {tab === 'Jobs' && <>
      <Panel title="Background job queue">
        {operations ? <div className="ds-chip-row">{Object.entries(operations.jobs).map(([status, count]) => <span className="ds-chip" key={status}><Pill status={status} /> {count}</span>)}{!Object.keys(operations.jobs).length && <span className="muted small">No jobs recorded.</span>}</div> : null}
        {jobs.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Job</th><th>Task</th><th>Status</th><th>Created</th><th>Completed</th></tr></thead><tbody>{jobs.map(job => <tr key={job.id}><td className="mono">{job.id.slice(0, 8)}</td><td>{job.task_name}{job.error_message && <div className="ds-cell-note">{job.error_message.slice(0, 100)}</div>}</td><td><Pill status={job.status} /></td><td>{new Date(job.created_at).toLocaleString()}</td><td>{job.completed_at ? new Date(job.completed_at).toLocaleString() : '—'}</td></tr>)}</tbody></table></div> : <EmptyState>No jobs to show yet.</EmptyState>}
      </Panel>
      {isAdmin && <Panel title="Worker recovery" action={<span className="tag">Administrator only</span>}>
        <p className="muted small">Preview jobs stuck in queued, running or queue-failed states for at least 30 minutes. Confirm only after checking worker health and logs; requeue preserves the existing job ID and payload.</p>
        <button className="secondary-button" disabled={recoveryBusy} onClick={() => void recoverStaleJobs(false)}>Preview stale jobs</button>
        {recovery && <div className="result-card"><strong>{recovery.mode} · {recovery.candidate_count} candidate(s)</strong><small>{recovery.warning}</small>
          {recovery.candidates?.map(job => <div className="list-row" key={job.id}><span className="mono">{job.id.slice(0, 8)} · {job.task_name}</span><span>{job.status}</span></div>)}
          {recovery.results?.map(job => <div className="list-row" key={job.job_id}><span className="mono">{job.job_id.slice(0, 8)}</span><span>{job.status}</span></div>)}
          {recovery.mode === 'DRY_RUN' && recovery.candidate_count > 0 && <button className="primary-button" disabled={recoveryBusy} onClick={() => void recoverStaleJobs(true)}>Confirm requeue {recovery.candidate_count} job(s)</button>}</div>}
      </Panel>}
    </>}

    {tab === 'Settings' && <>
      <Panel title="Monitoring tools">
        <p className="muted small">Local Compose endpoints for service metrics and traces. These tools are loopback-bound by default and should not be exposed publicly without authentication and network policy.</p>
        <div className="ops-tool-links">{tools.map(([label, href]) => <a key={label} href={href} target="_blank" rel="noreferrer">{label} ↗</a>)}</div>
      </Panel>
      <Panel title="Access model">
        <p className="muted">Self-registration creates a Research Analyst account only; Google sign-in follows the same rule. The first platform administrator must be bootstrapped through the protected command-line script after database migrations.</p>
        <pre>python backend/scripts/create_admin.py --email admin@example.com --name "Platform Admin"</pre>
      </Panel>
    </>}
  </>;
}

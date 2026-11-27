import { Fragment, useCallback, useEffect, useState, type FormEvent } from 'react';
import { Bell, Play, RefreshCw, ShieldCheck, Trash2 } from 'lucide-react';
import { apiRequest, type ApiOptions } from '../lib/api';
import { errorText, num, when, type AgentRow, type Watchlist } from '../lib/agentic';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Agents', 'Autonomy', 'Automation', 'Monitoring', 'Paper proposals', 'Evaluation', 'Usage'] as const;
type Tab = (typeof TABS)[number];
type Prompt = { prompt_version: string; release_status: string; effective_timestamp: string; change_note: string; system_instruction: string; permitted_tool_list: string[] };
type Autonomy = { level: number; levels: Record<string, string>; history: { previous_level: number; new_level: number; actor_id: string; reason: string; created_at: string }[] };
type Schedule = { id: string; name: string; kind: string; interval_minutes: number; enabled: boolean; config: Record<string, unknown>; last_run_at: string | null; last_status: string | null; last_message: string | null };
type Schedules = { scheduler_enabled: boolean; autonomy_level: number; schedules: Schedule[]; guarantee: string };
type Sub = { id: string; subject: string; monitors: string[]; last_checked_at: string | null; created_at: string };
type Alert = { id: string; subject: string; kind: string; severity: string; message: string; acknowledged: boolean; created_at: string };
type Proposal = { id: string; run_id: string | null; account_id: string | null; symbol: string; side: string; quantity: number; reference_price: number; quote_time: string; status: string; risk_preview: Record<string, unknown>; created_at: string };
type EvalCase = { case_id: string; description: string };
type EvalResult = { suite: string; passed: number; total: number; mode: string; note: string; cases: { case_id: string; description: string; passed: boolean; detail: string }[] };
type Usage = { since: string; agents: Record<string, { executions: number; succeeded: number; failed: number; input_tokens: number; output_tokens: number; cost_usd: number; cost_known: boolean }> };
type Notification = { id: string; kind: string; title: string; body: string; read: boolean; created_at: string };

const KINDS = ['SCHEDULED_RESEARCH', 'MONITORING_CHECK', 'REFRESH_QUOTES', 'MARK_TO_MARKET', 'OUTCOME_EVALUATION', 'DRIFT_CHECK', 'EVALUATION_SUITE'];
const MONITORS = ['price_and_volatility', 'news', 'sec_filings', 'earnings_calendar', 'evidence_staleness'];

export function AgentControlPage({ token, roles }: { token: string; roles: string[] }) {
  const isAdmin = roles.includes('ADMIN');
  const canAutomate = roles.some(r => ['ADMIN', 'QUANT_RESEARCHER'].includes(r));
  const canResearch = roles.some(r => ['ADMIN', 'RESEARCH_ANALYST', 'QUANT_RESEARCHER'].includes(r));
  const canDecideProposal = roles.some(r => ['ADMIN', 'PORTFOLIO_ANALYST'].includes(r));
  const [tab, setTab] = useState<Tab>('Agents');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [agents, setAgents] = useState<AgentRow[]>([]);
  const [openAgent, setOpenAgent] = useState('');
  const [prompts, setPrompts] = useState<Prompt[]>([]);
  const [autonomy, setAutonomy] = useState<Autonomy | null>(null);
  const [level, setLevel] = useState(1);
  const [reason, setReason] = useState('');
  const [schedules, setSchedules] = useState<Schedules | null>(null);
  const [sf, setSf] = useState({ name: '', kind: 'MONITORING_CHECK', interval: '60', config: '{}' });
  const [subs, setSubs] = useState<Sub[]>([]);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [watchlists, setWatchlists] = useState<Watchlist[]>([]);
  const [subSymbol, setSubSymbol] = useState('');
  const [subMonitors, setSubMonitors] = useState<string[]>(MONITORS);
  const [wl, setWl] = useState({ name: '', symbols: '' });
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [cases, setCases] = useState<EvalCase[]>([]);
  const [evalRun, setEvalRun] = useState<EvalResult | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [notes, setNotes] = useState<Notification[]>([]);

  const get = useCallback(<T,>(path: string, set: (v: T) => void) => apiRequest<T>(path, { token }).then(set).catch(err => setError(prev => prev || errorText(err))), [token]);
  const refresh = useCallback(() => {
    setError('');
    void get<AgentRow[]>('/agents', setAgents);
    void get<Autonomy>('/agentic/autonomy', a => { setAutonomy(a); setLevel(a.level); });
    void get<Schedules>('/automation/schedules', setSchedules);
    void get<Sub[]>('/monitoring/subscriptions', setSubs);
    void get<Alert[]>('/monitoring/alerts', setAlerts);
    void get<Watchlist[]>('/agentic/watchlists', setWatchlists);
    void get<EvalCase[]>('/agentic/evaluation/cases', setCases);
    void get<Usage>('/agentic/usage?days=30', setUsage);
    void get<Notification[]>('/agentic/notifications', setNotes);
    if (canDecideProposal || roles.includes('RISK_REVIEWER') || roles.includes('QUANT_RESEARCHER')) void get<Proposal[]>('/agentic/paper-proposals', setProposals);
  }, [get, canDecideProposal, roles]);
  useEffect(() => { refresh(); }, [refresh]);

  async function act(path: string, init: ApiOptions, done: string) {
    setBusy(true); setError(''); setNotice('');
    try { const out = await apiRequest<unknown>(path, { token, ...init }); setNotice(done); refresh(); return out; }
    catch (err) { setError(errorText(err)); return null; } finally { setBusy(false); }
  }
  async function showPrompts(id: string) {
    if (openAgent === id) { setOpenAgent(''); return; }
    setOpenAgent(id);
    try { setPrompts(await apiRequest<Prompt[]>(`/agents/${id}/prompts`, { token })); } catch (err) { setError(errorText(err)); }
  }
  async function runEval() {
    setBusy(true); setError('');
    try { setEvalRun(await apiRequest<EvalResult>('/agentic/evaluation/run', { token, method: 'POST' })); } catch (err) { setError(errorText(err)); } finally { setBusy(false); }
  }
  function createSchedule(event: FormEvent) {
    event.preventDefault();
    let config: unknown;
    try { config = JSON.parse(sf.config || '{}'); } catch { setError('Config must be valid JSON.'); return; }
    void act('/automation/schedules', { method: 'POST', body: JSON.stringify({ name: sf.name, kind: sf.kind, interval_minutes: Number(sf.interval), enabled: false, config }) }, 'Schedule created (disabled). Enable it when ready.');
  }
  const unread = notes.filter(n => !n.read).length;

  return (
    <>
      <PageHeader title="Agent Control" subtitle="Registry, autonomy, automation and monitoring. Agents cannot raise their own autonomy and nothing here places orders."
        action={<button className="secondary-button" onClick={refresh}><RefreshCw size={14} /> Refresh</button>} />
      {error && <p className="error-banner" role="alert">{error}</p>}{notice && <p className="success-banner">{notice}</p>}
      <Tabs tabs={TABS} active={tab} onChange={setTab} />

      {tab === 'Agents' && <Panel title={`${agents.length} agents`} action={<small className="muted">disabled by default; enabling is an admin action</small>}>
        <div className="table-scroll"><table className="ds-table"><thead><tr><th>Agent</th><th>Mode</th><th>Prompt</th><th>Tools</th><th>State</th><th /></tr></thead><tbody>
          {agents.map(a => <Fragment key={a.agent_id}>
            <tr><td><strong>{a.name}</strong><div className="ds-cell-note">{a.description}</div></td><td>{a.execution_mode.toLowerCase()}</td><td>{a.prompt_version}</td><td>{a.allowed_tools.length}</td>
              <td><Pill status={a.runnable ? 'OK' : a.enabled ? 'PENDING' : 'CANCELLED'}>{a.runnable ? 'runnable' : a.enabled ? 'enabled, blocked' : 'disabled'}</Pill>{a.missing_dependencies.length > 0 && <div className="ds-cell-note">needs: {a.missing_dependencies.join(', ')}</div>}</td>
              <td className="ds-row-actions"><button className="secondary-button" onClick={() => void showPrompts(a.agent_id)}>{openAgent === a.agent_id ? 'Hide' : 'Details'}</button>
                {isAdmin && <button className="secondary-button" disabled={busy} onClick={() => void act(`/agents/${a.agent_id}/enabled`, { method: 'PUT', body: JSON.stringify({ enabled: !a.enabled }) }, `${a.name} ${a.enabled ? 'disabled' : 'enabled'}.`)}>{a.enabled ? 'Disable' : 'Enable'}</button>}</td></tr>
            {openAgent === a.agent_id && <tr key={`${a.agent_id}-d`}><td colSpan={6}>
              <p><strong>Responsibilities:</strong> {a.responsibilities.join('; ')}</p>
              <p><strong>Allowed tools:</strong> <small>{a.allowed_tools.join(', ')}</small></p>
              <p><strong>Prohibited:</strong> {a.prohibited_actions.join('; ')}</p>
              <p className="muted small">Limits: {a.limits.max_tool_calls} tool calls, {a.limits.max_iterations} iterations, {a.limits.timeout_seconds}s · model {a.model}</p>
              {prompts.map(p => <details key={p.prompt_version}><summary>Prompt {p.prompt_version} · {p.release_status} · {when(p.effective_timestamp)}</summary><pre className="ds-note" style={{ whiteSpace: 'pre-wrap' }}>{p.system_instruction}</pre>{p.change_note && <p className="ds-note">{p.change_note}</p>}</details>)}
            </td></tr>}
          </Fragment>)}
        </tbody></table></div></Panel>}

      {tab === 'Autonomy' && autonomy && <Panel title="Autonomy level" action={<Pill status="OK">Level {autonomy.level}</Pill>}>
        <ul>{Object.entries(autonomy.levels).map(([k, v]) => <li key={k}><strong>Level {k}</strong>: {v}</li>)}</ul>
        {isAdmin ? <div className="ag-form"><label>New level<select value={level} onChange={e => setLevel(Number(e.target.value))}>{[1, 2, 3].map(l => <option key={l} value={l}>Level {l}</option>)}</select></label>
          <label>Reason (audited)<input value={reason} onChange={e => setReason(e.target.value)} minLength={5} /></label>
          <button className="primary-button" disabled={busy || level === autonomy.level || reason.trim().length < 5} onClick={() => void act('/agentic/autonomy', { method: 'PUT', body: JSON.stringify({ level, reason }) }, `Autonomy set to level ${level}.`)}><ShieldCheck size={14} /> Change level</button></div>
          : <p className="inline-note">Only administrators can change the autonomy level.</p>}
        <p className="ds-note">Level 3 additionally requires AGENTIC_PAPER_PROPOSALS_ENABLED and a configured paper account. Even then agents only create pending proposals; a person approves, and orders are placed through Paper Execution.</p>
        <h3 className="ds-subhead">Change history</h3>
        {autonomy.history.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>When</th><th>Change</th><th>Reason</th></tr></thead><tbody>{autonomy.history.map(h => <tr key={h.created_at + h.new_level}><td>{when(h.created_at)}</td><td>{h.previous_level} → {h.new_level}</td><td>{h.reason}</td></tr>)}</tbody></table></div> : <EmptyState>No changes recorded; the default is Level 1.</EmptyState>}
      </Panel>}

      {tab === 'Automation' && schedules && <>
        <div className="ds-kpis ds-kpis-flat"><Kpi label="Scheduler" value={schedules.scheduler_enabled ? 'Enabled' : 'Disabled'} sub="AGENTIC_SCHEDULER_ENABLED" tone={schedules.scheduler_enabled ? 'up' : 'neutral'} /><Kpi label="Autonomy" value={`Level ${schedules.autonomy_level}`} sub={schedules.autonomy_level < 2 ? 'schedules need level 2' : undefined} /></div>
        <p className="inline-note">{schedules.guarantee}.</p>
        {canAutomate && <Panel title="New schedule"><form className="ag-form" onSubmit={createSchedule}>
          <label>Name<input required minLength={3} value={sf.name} onChange={e => setSf({ ...sf, name: e.target.value })} /></label>
          <label>Kind<select value={sf.kind} onChange={e => setSf({ ...sf, kind: e.target.value })}>{KINDS.map(k => <option key={k} value={k}>{k.replaceAll('_', ' ').toLowerCase()}</option>)}</select></label>
          <label>Every (minutes, ≥ 5)<input type="number" min={5} value={sf.interval} onChange={e => setSf({ ...sf, interval: e.target.value })} /></label>
          <label>Config (JSON)<textarea rows={3} value={sf.config} onChange={e => setSf({ ...sf, config: e.target.value })} placeholder='{"ticker":"AAPL","research_depth":"QUICK_SCAN"}' /></label>
          <button className="primary-button" disabled={busy}>Create (disabled)</button></form></Panel>}
        <Panel title="Schedules">{schedules.schedules.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Name</th><th>Kind</th><th>Every</th><th>Last run</th><th>State</th><th /></tr></thead><tbody>
          {schedules.schedules.map(s => <tr key={s.id}><td>{s.name}</td><td>{s.kind.replaceAll('_', ' ').toLowerCase()}</td><td>{s.interval_minutes} min</td>
            <td>{when(s.last_run_at)}{s.last_status && <div className="ds-cell-note"><Pill status={s.last_status === 'OK' ? 'OK' : s.last_status === 'FAILED' || s.last_status === 'BLOCKED' ? 'FAILED' : 'PENDING'}>{s.last_status}</Pill> {s.last_message}</div>}</td>
            <td><Pill status={s.enabled ? 'OK' : 'CANCELLED'}>{s.enabled ? 'enabled' : 'disabled'}</Pill></td>
            <td className="ds-row-actions">{canAutomate && <>
              <button className="secondary-button" disabled={busy} onClick={() => void act(`/automation/schedules/${s.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: !s.enabled }) }, s.enabled ? 'Schedule disabled.' : 'Schedule enabled.')}>{s.enabled ? 'Disable' : 'Enable'}</button>
              <button className="secondary-button" disabled={busy} title="Run now" onClick={() => void act(`/automation/schedules/${s.id}/run-now`, { method: 'POST' }, 'Queued.')}><Play size={12} /></button>
              <button className="secondary-button" disabled={busy} title="Delete" onClick={() => void act(`/automation/schedules/${s.id}`, { method: 'DELETE' }, 'Schedule deleted.')}><Trash2 size={12} /></button></>}</td></tr>)}
        </tbody></table></div> : <EmptyState>No schedules.</EmptyState>}</Panel></>}

      {tab === 'Monitoring' && <>
        <div className="ds-grid-2-even">
          <Panel title="Subscriptions">
            {canResearch && <form className="ag-form" onSubmit={e => { e.preventDefault(); void act('/monitoring/subscriptions', { method: 'POST', body: JSON.stringify({ symbol: subSymbol, monitors: subMonitors }) }, 'Subscribed.').then(() => setSubSymbol('')); }}>
              <label>Symbol<input required value={subSymbol} onChange={e => setSubSymbol(e.target.value.toUpperCase())} maxLength={16} /></label>
              <div className="ds-chip-row">{MONITORS.map(m => <label key={m} className="ds-chip"><input type="checkbox" checked={subMonitors.includes(m)} onChange={() => setSubMonitors(p => p.includes(m) ? p.filter(x => x !== m) : [...p, m])} /> {m.replaceAll('_', ' ')}</label>)}</div>
              <button className="primary-button" disabled={busy || !subMonitors.length}>Subscribe</button></form>}
            {subs.length ? <ul className="ds-activity">{subs.map(s => <li key={s.id}><div><strong>{s.subject}</strong><div className="ds-cell-note">{s.monitors.join(', ')} · last checked {when(s.last_checked_at)}</div></div>
              {canResearch && <button className="secondary-button" onClick={() => void act(`/monitoring/subscriptions/${s.id}`, { method: 'DELETE' }, 'Unsubscribed.')}>Remove</button>}</li>)}</ul> : <EmptyState>No subscriptions. Approving a research report creates one.</EmptyState>}
          </Panel>
          <Panel title="Watchlists">
            {canResearch && <form className="ag-form" onSubmit={e => { e.preventDefault(); void act('/agentic/watchlists', { method: 'POST', body: JSON.stringify({ name: wl.name, symbols: wl.symbols.split(/[ ,]+/).filter(Boolean) }) }, 'Watchlist saved.').then(() => setWl({ name: '', symbols: '' })); }}>
              <label>Name<input required value={wl.name} onChange={e => setWl({ ...wl, name: e.target.value })} /></label><label>Symbols (comma separated)<input required value={wl.symbols} onChange={e => setWl({ ...wl, symbols: e.target.value })} /></label><button className="primary-button" disabled={busy}>Save</button></form>}
            {watchlists.length ? <ul className="ds-activity">{watchlists.map(w => <li key={w.id}><div><strong>{w.name}</strong><div className="ds-cell-note">{w.symbols.join(', ')}</div></div>{canResearch && <button className="secondary-button" onClick={() => void act(`/agentic/watchlists/${w.id}`, { method: 'DELETE' }, 'Watchlist deleted.')}><Trash2 size={12} /></button>}</li>)}</ul> : <EmptyState>No watchlists.</EmptyState>}
          </Panel>
        </div>
        <Panel title="Alerts">{alerts.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>When</th><th>Symbol</th><th>Alert</th><th>Severity</th><th /></tr></thead><tbody>
          {alerts.map(a => <tr key={a.id}><td>{when(a.created_at)}</td><td>{a.subject}</td><td className="ds-cell-wide">{a.message}</td><td><Pill status={a.severity === 'WARNING' ? 'PENDING' : 'muted'}>{a.severity}</Pill></td>
            <td>{a.acknowledged ? <small className="muted">acknowledged</small> : <button className="secondary-button" onClick={() => void act(`/monitoring/alerts/${a.id}/acknowledge`, { method: 'POST' }, 'Alert acknowledged.')}>Acknowledge</button>}</td></tr>)}</tbody></table></div> : <EmptyState>No alerts. Alerts appear when the scheduled monitoring check finds new filings, news events, price moves or upcoming earnings.</EmptyState>}</Panel>
        <Panel title={`Notifications${unread ? ` (${unread} unread)` : ''}`} action={<Bell size={14} />}>{notes.length ? <ul className="ds-activity">{notes.map(n => <li key={n.id}><div><strong>{n.title}</strong><div className="ds-cell-note">{n.body} · {when(n.created_at)}</div></div>
          {!n.read && <button className="secondary-button" onClick={() => void act(`/agentic/notifications/${n.id}/read`, { method: 'POST' }, 'Marked read.')}>Mark read</button>}</li>)}</ul> : <EmptyState>No notifications.</EmptyState>}</Panel>
      </>}

      {tab === 'Paper proposals' && <Panel title="Agent-created paper proposals" action={<small className="muted">preview only · never an order</small>}>
        {proposals.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Symbol</th><th>Side</th><th>Qty</th><th>Reference</th><th>Quote time</th><th>Status</th><th /></tr></thead><tbody>
          {proposals.map(p => <tr key={p.id}><td>{p.symbol}</td><td>{p.side}</td><td>{num(p.quantity, 4)}</td><td>{num(p.reference_price)}</td><td>{when(p.quote_time)}</td><td><Pill status={p.status === 'PENDING_APPROVAL' ? 'PENDING' : p.status === 'APPROVED' ? 'OK' : 'REJECTED'}>{p.status.replaceAll('_', ' ').toLowerCase()}</Pill></td>
            <td className="ds-row-actions">{canDecideProposal && p.status === 'PENDING_APPROVAL' && <><button className="secondary-button" disabled={busy} onClick={() => void act(`/agentic/paper-proposals/${p.id}/decision`, { method: 'POST', body: JSON.stringify({ decision: 'APPROVED' }) }, 'Approved. Submit it from Paper Execution.')}>Approve</button>
              <button className="secondary-button" disabled={busy} onClick={() => void act(`/agentic/paper-proposals/${p.id}/decision`, { method: 'POST', body: JSON.stringify({ decision: 'REJECTED' }) }, 'Rejected.')}>Reject</button></>}</td></tr>)}</tbody></table></div>
          : <EmptyState>No proposals. They exist only at autonomy Level 3 with paper proposals enabled and a configured paper account.</EmptyState>}
        <p className="ds-note">Approving a proposal does not place an order. Orders are submitted through the Paper Execution page, which applies its own risk checks and kill switch.</p></Panel>}

      {tab === 'Evaluation' && <Panel title="Evaluation cases" action={roles.some(r => ['ADMIN', 'QUANT_RESEARCHER', 'MODEL_REVIEWER'].includes(r)) ? <button className="primary-button" disabled={busy} onClick={() => void runEval()}><Play size={14} /> Run suite</button> : undefined}>
        {!evalRun && <ul>{cases.map(c => <li key={c.case_id}><strong>{c.case_id.replaceAll('_', ' ')}</strong>: {c.description}</li>)}</ul>}
        {evalRun && <><div className="ds-kpis ds-kpis-flat"><Kpi label="Passed" value={`${evalRun.passed} / ${evalRun.total}`} tone={evalRun.passed === evalRun.total ? 'up' : 'down'} /><Kpi label="Mode" value={evalRun.mode.replaceAll('_', ' ')} /></div>
          <div className="table-scroll"><table className="ds-table"><thead><tr><th>Case</th><th>Result</th><th>Detail</th></tr></thead><tbody>{evalRun.cases.map(c => <tr key={c.case_id}><td>{c.description}</td><td><Pill status={c.passed ? 'OK' : 'FAILED'}>{c.passed ? 'pass' : 'fail'}</Pill></td><td className="ds-cell-wide"><small>{c.detail}</small></td></tr>)}</tbody></table></div>
          <p className="ds-note">{evalRun.note}</p></>}
      </Panel>}

      {tab === 'Usage' && <Panel title="Agent usage, last 30 days">{usage && Object.keys(usage.agents).length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Agent</th><th>Runs</th><th>Failed</th><th>Input tokens</th><th>Output tokens</th><th>Cost</th></tr></thead><tbody>
        {Object.entries(usage.agents).map(([id, u]) => <tr key={id}><td>{id.replaceAll('_', ' ')}</td><td>{u.executions}</td><td>{u.failed}</td><td>{num(u.input_tokens, 0)}</td><td>{num(u.output_tokens, 0)}</td><td>{u.cost_known ? `$${num(u.cost_usd, 4)}` : 'not priced'}</td></tr>)}</tbody></table></div> : <EmptyState>No agent executions in this period.</EmptyState>}
        <p className="ds-note">Cost appears only when model prices are configured (AGENTIC_PRICE_INPUT_PER_MTOK / AGENTIC_PRICE_OUTPUT_PER_MTOK).</p></Panel>}
    </>
  );
}

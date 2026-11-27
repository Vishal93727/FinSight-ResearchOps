import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { Ban, CheckCircle2, PlayCircle, RefreshCw, RotateCcw, Send, XCircle } from 'lucide-react';
import { apiRequest, type ApiOptions } from '../lib/api';
import {
  TERMINAL_STATUSES, errorText, num, streamRunProgress, when,
  type AgenticStatus, type AgentRow, type EvidenceRow, type ExecutionRow, type Report, type RunDetail, type RunSummary, type Watchlist,
} from '../lib/agentic';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Progress', 'Report', 'Evidence', 'Agents & cost'] as const;
type Tab = (typeof TABS)[number];
const DEPTHS = ['QUICK_SCAN', 'STANDARD_RESEARCH', 'DEEP_RESEARCH', 'FULL_QUANTITATIVE_RESEARCH'] as const;

export function AgenticResearchPage({ token, roles }: { token: string; roles: string[] }) {
  const canRun = roles.some(r => ['ADMIN', 'RESEARCH_ANALYST', 'QUANT_RESEARCHER'].includes(r));
  const canReview = roles.some(r => ['ADMIN', 'RISK_REVIEWER', 'RESEARCH_ANALYST', 'QUANT_RESEARCHER'].includes(r));
  const [status, setStatus] = useState<AgenticStatus | null>(null);
  const [agents, setAgents] = useState<AgentRow[]>([]);
  const [watchlists, setWatchlists] = useState<Watchlist[]>([]);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selected, setSelected] = useState('');
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [reportNote, setReportNote] = useState('');
  const [evidence, setEvidence] = useState<EvidenceRow[]>([]);
  const [executions, setExecutions] = useState<ExecutionRow[]>([]);
  const [tab, setTab] = useState<Tab>('Progress');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState(false);
  const [comment, setComment] = useState('');
  const [verifiedOnly, setVerifiedOnly] = useState(false);
  const [form, setForm] = useState({ ticker: '', watchlist_id: '', research_question: '', research_depth: 'STANDARD_RESEARCH', require_market_data: false, cost_limit_usd: '', selected_agents: [] as string[] });
  const abort = useRef<AbortController | null>(null);

  const loadRuns = useCallback(async () => {
    try { setRuns(await apiRequest<RunSummary[]>('/agentic/runs?limit=50', { token })); } catch (err) { setError(errorText(err)); }
  }, [token]);

  const loadRun = useCallback(async (id: string) => {
    if (!id) return;
    try {
      const d = await apiRequest<RunDetail>(`/agentic/runs/${id}`, { token });
      setDetail(d);
      const [ev, ex] = await Promise.all([
        apiRequest<EvidenceRow[]>(`/agentic/runs/${id}/evidence`, { token }),
        apiRequest<ExecutionRow[]>(`/agentic/runs/${id}/executions`, { token }),
      ]);
      setEvidence(ev); setExecutions(ex);
      try { setReport(await apiRequest<Report>(`/agentic/runs/${id}/report`, { token })); setReportNote(''); }
      catch (err) { setReport(null); setReportNote(errorText(err)); }
    } catch (err) { setError(errorText(err)); }
  }, [token]);

  useEffect(() => {
    void loadRuns();
    apiRequest<AgenticStatus>('/agentic/status', { token }).then(setStatus).catch(err => setError(errorText(err)));
    apiRequest<AgentRow[]>('/agents', { token }).then(setAgents).catch(() => undefined);
    apiRequest<Watchlist[]>('/agentic/watchlists', { token }).then(setWatchlists).catch(() => undefined);
  }, [token, loadRuns]);

  useEffect(() => {
    abort.current?.abort();
    setDetail(null); setReport(null); setEvidence([]); setExecutions([]);
    if (!selected) return undefined;
    void loadRun(selected);
    const controller = new AbortController();
    abort.current = controller;
    setLive(true);
    streamRunProgress(selected, token, event => {
      setDetail(prev => (prev ? { ...prev, status: event.status, cost_usd: event.cost_usd } : prev));
      setRuns(prev => prev.map(r => (r.id === selected ? { ...r, status: event.status, cost_usd: event.cost_usd } : r)));
    }, controller.signal)
      .then(() => loadRun(selected))
      .catch(err => { if (!controller.signal.aborted) setError(errorText(err)); })
      .finally(() => { if (!controller.signal.aborted) setLive(false); });
    return () => controller.abort();
  }, [selected, token, loadRun]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true); setError(''); setNotice('');
    try {
      const body = {
        ticker: form.ticker.trim() || null, watchlist_id: form.watchlist_id || null, research_question: form.research_question.trim(), research_depth: form.research_depth,
        require_market_data: form.require_market_data, selected_agents: form.selected_agents, cost_limit_usd: form.cost_limit_usd ? Number(form.cost_limit_usd) : null,
        idempotency_key: crypto.randomUUID(),
      };
      const out = await apiRequest<{ created: boolean; runs: { run_id: string; status: string }[] }>('/agentic/runs', { token, method: 'POST', body: JSON.stringify(body) });
      setNotice(`${out.runs.length} research run${out.runs.length > 1 ? 's' : ''} queued.`);
      await loadRuns();
      setSelected(out.runs[0].run_id); setTab('Progress');
    } catch (err) { setError(errorText(err)); } finally { setBusy(false); }
  }

  async function act(path: string, init: ApiOptions, done: string) {
    setBusy(true); setError(''); setNotice('');
    try { await apiRequest(path, { token, ...init }); setNotice(done); await loadRuns(); if (selected) { await loadRun(selected); } }
    catch (err) { setError(errorText(err)); } finally { setBusy(false); }
  }

  const running = detail && !TERMINAL_STATUSES.includes(detail.status);
  const awaiting = detail?.status === 'AWAITING_HUMAN_REVIEW';
  const toggleAgent = (id: string) => setForm(f => ({ ...f, selected_agents: f.selected_agents.includes(id) ? f.selected_agents.filter(a => a !== id) : [...f.selected_agents, id] }));
  const totalCost = executions.reduce((sum, e) => sum + (e.cost_usd ?? 0), 0);
  const unknownCost = executions.some(e => e.cost_usd === null);
  const caps = status?.capabilities ?? {};

  return (
    <>
      <PageHeader title="Agentic Research" subtitle="Evidence-grounded multi-agent research runs. Every claim must cite stored evidence; nothing here places orders."
        action={<button className="secondary-button" onClick={() => { void loadRuns(); if (selected) void loadRun(selected); }}><RefreshCw size={14} /> Refresh</button>} />
      {error && <p className="error-banner" role="alert">{error}</p>}{notice && <p className="success-banner">{notice}</p>}

      <div className="ds-kpis ds-kpis-flat">
        <Kpi label="Autonomy level" value={status ? `Level ${status.autonomy_level}` : '—'} sub={status?.autonomy_level === 1 ? 'Assisted research only' : undefined} />
        <Kpi label="LLM agents" value={caps.llm ? 'Configured' : 'Not configured'} sub={`${status?.enabled_agents.length ?? 0} agent(s) enabled`} tone={caps.llm ? 'up' : 'neutral'} />
        <Kpi label="Market data" value={caps.market_data ? 'Configured' : 'Not configured'} sub="live probe: Live Market Data page" tone={caps.market_data ? 'up' : 'down'} />
        <Kpi label="SEC · FRED · News" value={`${caps.sec_edgar ? 'SEC ' : ''}${caps.fred ? 'FRED ' : ''}${caps.news ? 'News' : ''}`.trim() || 'None configured'} />
      </div>
      {status && !caps.llm && <p className="inline-note">No Anthropic key is configured, so runs use the rule-based thesis and the agent-analysis step is reported as unavailable. Evidence collection, verification and reporting still run.</p>}

      <div className="ds-grid-2">
        <Panel title="Start a research run">
          {canRun ? (
            <form className="ag-form" onSubmit={e => void submit(e)}>
              <label>Ticker<input value={form.ticker} onChange={e => setForm({ ...form, ticker: e.target.value.toUpperCase() })} placeholder="e.g. AAPL" maxLength={16} /></label>
              <label>…or watchlist<select value={form.watchlist_id} onChange={e => setForm({ ...form, watchlist_id: e.target.value })}><option value="">None</option>{watchlists.map(w => <option key={w.id} value={w.id}>{w.name} ({w.symbols.length})</option>)}</select></label>
              <label>Research question<textarea rows={3} required minLength={3} value={form.research_question} onChange={e => setForm({ ...form, research_question: e.target.value })} placeholder="What drives margins and what are the main risks?" /></label>
              <label>Depth<select value={form.research_depth} onChange={e => setForm({ ...form, research_depth: e.target.value })}>{DEPTHS.map(d => <option key={d} value={d}>{d.replaceAll('_', ' ').toLowerCase()}</option>)}</select></label>
              <label>Cost limit (USD, optional)<input type="number" min="0" step="0.01" value={form.cost_limit_usd} onChange={e => setForm({ ...form, cost_limit_usd: e.target.value })} /></label>
              <label className="ds-check"><input type="checkbox" checked={form.require_market_data} onChange={e => setForm({ ...form, require_market_data: e.target.checked })} /> Fail the run if live market data is unavailable</label>
              <details><summary>Choose agents ({form.selected_agents.length || 'all required by depth'})</summary>
                <div className="ds-chip-row">{agents.map(a => <label key={a.agent_id} className="ds-chip" title={a.missing_dependencies.length ? `Missing: ${a.missing_dependencies.join(', ')}` : a.description}>
                  <input type="checkbox" checked={form.selected_agents.includes(a.agent_id)} onChange={() => toggleAgent(a.agent_id)} /> {a.name} {!a.runnable && <small>(not runnable)</small>}</label>)}</div>
              </details>
              <button className="primary-button" disabled={busy || (!form.ticker && !form.watchlist_id)}><Send size={14} /> Queue research run</button>
            </form>
          ) : <EmptyState>Your role cannot start research runs.</EmptyState>}
        </Panel>
        <Panel title="Recent runs">
          {runs.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Subject</th><th>Depth</th><th>Status</th><th>Created</th></tr></thead><tbody>
            {runs.map(r => <tr key={r.id} className={r.id === selected ? 'is-selected' : ''} onClick={() => setSelected(r.id)} style={{ cursor: 'pointer' }}>
              <td title={r.research_question}><strong>{r.ticker ?? '—'}</strong></td><td>{r.research_depth.replaceAll('_', ' ').toLowerCase()}</td><td><Pill status={r.status}>{r.status.replaceAll('_', ' ').toLowerCase()}</Pill></td><td>{when(r.created_at)}</td></tr>)}
          </tbody></table></div> : <EmptyState>No runs yet. Start one on the left.</EmptyState>}
        </Panel>
      </div>

      {selected && detail && (
        <Panel title={`Run ${selected.slice(0, 8)} · ${String(detail.request.ticker ?? '')}`} action={<div className="ds-actions">
          <Pill status={detail.status} />{live && <span className="tag">live</span>}
          {canRun && running && <button className="secondary-button" disabled={busy} onClick={() => void act(`/agentic/runs/${selected}/cancel`, { method: 'POST' }, 'Cancellation requested.')}><Ban size={14} /> Cancel</button>}
          {canRun && detail.status === 'FAILED' && <button className="secondary-button" disabled={busy} onClick={() => void act(`/agentic/runs/${selected}/resume`, { method: 'POST' }, 'Run re-queued from its last checkpoint.')}><RotateCcw size={14} /> Resume</button>}
        </div>}>
          <Tabs tabs={TABS} active={tab} onChange={setTab} />
          {detail.errors.map(e => <p key={e.code + e.message} className="error-banner">{e.code}: {e.message}</p>)}
          {tab === 'Progress' && <>
            <div className="ds-kpis ds-kpis-flat"><Kpi label="Data cutoff" value={when(detail.data_cutoff)} /><Kpi label="Cost" value={`$${num(detail.cost_usd, 4)}`} sub={detail.cost_limit_usd ? `limit $${num(detail.cost_limit_usd)}` : 'no limit set'} />
              <Kpi label="Nodes done" value={`${detail.nodes.length} / 29`} /><Kpi label="Warnings" value={detail.warnings.length} /></div>
            <div className="table-scroll"><table className="ds-table"><thead><tr><th>Node</th><th>Outcome</th><th>Message</th><th>Attempts</th></tr></thead><tbody>
              {detail.nodes.map(n => <tr key={n.node}><td>{n.node.replaceAll('_', ' ')}</td><td><Pill status={n.outcome === 'UNAVAILABLE' ? 'PENDING' : n.outcome} >{n.outcome}</Pill></td><td className="ds-cell-wide">{n.message}</td><td>{n.attempts}</td></tr>)}
            </tbody></table></div>
            {detail.missing_data.length > 0 && <p className="inline-note">Missing data (nothing was invented to fill it): {detail.missing_data.join('; ')}</p>}
            {detail.warnings.length > 0 && <ul className="ds-note">{detail.warnings.map(w => <li key={w}>{w}</li>)}</ul>}
          </>}
          {tab === 'Report' && (report ? <>
            <p>{report.executive_summary}</p>
            <p className="muted small">Generated {when(report.generated_at)} · data cutoff {when(report.data_cutoff)} · status {report.status}</p>
            {report.thesis && <><h3 className="ds-subhead">Thesis ({report.thesis.mode?.replaceAll('_', ' ')})</h3>
              <div className="ds-grid-2-even"><div><strong>Bullish</strong><ul>{(report.thesis.bullish ?? []).map(b => <li key={b}>{b}</li>)}</ul></div><div><strong>Bearish</strong><ul>{(report.thesis.bearish ?? []).map(b => <li key={b}>{b}</li>)}</ul></div></div>
              {report.thesis.method && <p className="ds-note">Method: {report.thesis.method}</p>}</>}
            <h3 className="ds-subhead">Verified findings</h3>
            {report.findings.length ? <ul>{report.findings.map(f => <li key={f.evidence_id}>{f.statement} <small className="muted">[{f.source ?? 'source'}{f.source_tier ? ` · tier ${f.source_tier}` : ''}{f.url ? <> · <a href={f.url} target="_blank" rel="noreferrer">link</a></> : null}]</small></li>)}</ul> : <EmptyState>No factual findings: evidence was insufficient.</EmptyState>}
            {report.agent_claims.length > 0 && <><h3 className="ds-subhead">Agent claims that passed verification</h3><ul>{report.agent_claims.map(c => <li key={c.claim}>{c.claim} <Pill status={c.support === 'SUPPORTED' ? 'OK' : 'PENDING'}>{c.support}</Pill></li>)}</ul></>}
            {report.market_context?.last_bar && <p className="ds-note">Last bar from {report.market_context.provider}: {JSON.stringify(report.market_context.last_bar)}</p>}
            {report.risk && <p className="ds-note">Deterministic risk: {String(report.risk.level ?? 'UNKNOWN')}</p>}
            <h3 className="ds-subhead">Provenance</h3>
            <div className="table-scroll"><table className="ds-table"><thead><tr><th>Source node</th><th>Outcome</th><th>Provider</th><th>Retrieved</th></tr></thead><tbody>{report.provenance.map(p => <tr key={p.node}><td>{p.node.replaceAll('_', ' ')}</td><td><Pill status={p.outcome} /></td><td>{p.provider ?? '—'}</td><td>{when(p.retrieved_at)}</td></tr>)}</tbody></table></div>
            <h3 className="ds-subhead">Limitations</h3><ul className="ds-note">{report.limitations.map(l => <li key={l}>{l}</li>)}</ul>
            <p className="ds-note">{report.disclaimer}</p>
            {awaiting && canReview && <div className="ag-form"><h3 className="ds-subhead">Human review</h3>
              <label>Comment (required to reject)<textarea rows={2} value={comment} onChange={e => setComment(e.target.value)} /></label>
              <div className="ds-actions">
                <button className="primary-button" disabled={busy} onClick={() => void act(`/agentic/runs/${selected}/decision`, { method: 'POST', body: JSON.stringify({ decision: 'APPROVED', comment }) }, 'Report approved; monitoring created.')}><CheckCircle2 size={14} /> Approve</button>
                <button className="secondary-button" disabled={busy || !comment.trim()} onClick={() => void act(`/agentic/runs/${selected}/decision`, { method: 'POST', body: JSON.stringify({ decision: 'REJECTED', comment }) }, 'Report rejected.')}><XCircle size={14} /> Reject</button>
              </div></div>}
          </> : <EmptyState>{reportNote || 'No report yet.'}</EmptyState>)}
          {tab === 'Evidence' && <>
            <label className="ds-check"><input type="checkbox" checked={verifiedOnly} onChange={e => setVerifiedOnly(e.target.checked)} /> Verified only</label>
            {evidence.filter(e => !verifiedOnly || e.verified).length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Evidence</th><th>Provider</th><th>Tier</th><th>Published</th><th>Verified</th><th>SHA-256</th></tr></thead><tbody>
              {evidence.filter(e => !verifiedOnly || e.verified).map(e => <tr key={e.evidence_id}><td className="ds-cell-wide"><strong>{e.title}</strong><div className="ds-cell-note">{e.excerpt}</div>{e.url && <a href={e.url} target="_blank" rel="noreferrer">source</a>}</td><td>{e.provider ?? e.kind}</td><td>{e.source_tier ?? '—'}</td><td>{when(e.published_at)}</td><td><Pill status={e.verified ? 'VERIFIED' : 'PENDING'}>{e.verified ? 'verified' : 'unverified'}</Pill></td><td title={e.text_sha256}><code>{e.text_sha256.slice(0, 10)}…</code></td></tr>)}
            </tbody></table></div> : <EmptyState>No evidence stored for this run.</EmptyState>}
          </>}
          {tab === 'Agents & cost' && <>
            <div className="ds-kpis ds-kpis-flat"><Kpi label="Agent executions" value={executions.length} /><Kpi label="Input tokens" value={num(executions.reduce((s, e) => s + e.input_tokens, 0), 0)} /><Kpi label="Output tokens" value={num(executions.reduce((s, e) => s + e.output_tokens, 0), 0)} />
              <Kpi label="Cost" value={unknownCost && !totalCost ? 'Not priced' : `$${num(totalCost, 4)}`} sub={unknownCost ? 'a model price is not configured' : undefined} /></div>
            {executions.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Agent</th><th>Prompt</th><th>Status</th><th>Tools used</th><th>Time</th></tr></thead><tbody>
              {executions.map(e => <tr key={e.execution_id}><td>{e.agent_id.replaceAll('_', ' ')}</td><td>{e.prompt_version}</td><td><Pill status={e.status} />{e.error_code && <div className="ds-cell-note">{e.error_code}</div>}</td><td className="ds-cell-wide">{e.tool_calls.length ? e.tool_calls.map(c => `${c.tool}${c.ok ? '' : ' ✗'}`).join(', ') : '—'}</td><td>{num(e.duration_seconds, 1)} s</td></tr>)}
            </tbody></table></div> : <EmptyState>No LLM agents ran in this run (none enabled, or no Anthropic key).</EmptyState>}
            <p className="ds-note">Only structured outputs and tool-call names are stored. Model reasoning text is neither stored nor shown.</p>
          </>}
        </Panel>
      )}
      {!selected && <EmptyState><PlayCircle size={14} /> Select or start a run to see progress, the report and its evidence.</EmptyState>}
    </>
  );
}

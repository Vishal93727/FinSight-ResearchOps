import { useEffect, useMemo, useState } from 'react';
import { BadgeCheck, GitBranch, RefreshCw, ShieldCheck, XCircle } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Models', 'Reviews', 'Approvals', 'Audit Log'] as const;
type Tab = (typeof TABS)[number];
type Decision = { id: string; decision: string; reviewer_user_id: string; comment: string | null; created_at: string };
type AuditEvent = { id: string; actor_user_id: string | null; action: string; resource_type: string; resource_id: string | null; created_at: string; details: Record<string, unknown> };
const riskPill = (value: string) => (value === 'PASS' ? 'PASS' : value === 'REJECT' ? 'REJECTED' : value);

type Evaluation = { id: string; model_family: string; metrics: Record<string, unknown>; status: string; dataset_snapshot_id: string; feature_set_version_id: string };
type RLEvaluation = { id: string; algorithm: string; metrics: Record<string, unknown>; status: string; out_of_sample: boolean; dataset_snapshot_id: string; feature_set_version_id: string };
type ModelVersion = { id: string; model_key: string; version: string; model_family: string; source_evaluation_id: string | null; source_rl_evaluation_id: string | null; artifact_uri: string | null; artifact_sha256: string | null; dataset_snapshot_id: string | null; feature_set_version_id: string | null; metrics: Record<string, unknown>; risk_decision: string; state: string; created_by: string };
type RiskReview = { decision: string; policy_version: string; limits: Record<string, unknown>; observed_metrics: Record<string, unknown>; breaches: Array<Record<string, unknown>>; warnings: Array<Record<string, unknown>>; deterministic: boolean; override_allowed: boolean };

export function ModelGovernancePage({ token, userId, roles }: { token: string; userId: string; roles: string[] }) {
  const [models, setModels] = useState<ModelVersion[]>([]);
  const [evaluations, setEvaluations] = useState<Evaluation[]>([]);
  const [rlEvaluations, setRlEvaluations] = useState<RLEvaluation[]>([]);
  const [sourceType, setSourceType] = useState<'supervised' | 'rl'>('supervised');
  const [sourceId, setSourceId] = useState('');
  const [modelKey, setModelKey] = useState('financial-alpha');
  const [version, setVersion] = useState('1.0.0');
  const [selectedRisk, setSelectedRisk] = useState<RiskReview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [tab, setTab] = useState<Tab>('Models');
  const [decisionModelId, setDecisionModelId] = useState('');
  const [decisions, setDecisions] = useState<Decision[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEvent[] | null>(null);
  const isReviewer = roles.includes('ADMIN') || roles.includes('RISK_REVIEWER');
  const isAdmin = roles.includes('ADMIN');
  const canRegister = isAdmin || roles.includes('QUANT_RESEARCHER');
  const sources = useMemo(() => sourceType === 'supervised'
    ? evaluations.filter(item => item.status === 'SUCCEEDED')
    : rlEvaluations.filter(item => item.status === 'SUCCEEDED' && item.out_of_sample), [sourceType, evaluations, rlEvaluations]);

  async function refresh() {
    setBusy(true); setError('');
    try {
      const [nextModels, nextEvaluations, nextRl] = await Promise.all([
        apiRequest<ModelVersion[]>('/governance/models', { token }),
        apiRequest<Evaluation[]>('/ml/evaluations', { token }),
        apiRequest<RLEvaluation[]>('/rl/evaluations', { token }),
      ]);
      setModels(nextModels); setEvaluations(nextEvaluations); setRlEvaluations(nextRl);
      if (!sourceId && sources.length) setSourceId(sources[0].id);
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to load model registry'); }
    finally { setBusy(false); }
  }
  useEffect(() => { void refresh(); }, [token]);
  useEffect(() => {
    if (sources.length && !sources.some(item => item.id === sourceId)) setSourceId(sources[0].id);
    if (!sources.length && sourceId) setSourceId('');
  }, [sources, sourceId]);

  async function register() {
    setBusy(true); setError(''); setNotice('');
    try {
      const payload = sourceType === 'supervised'
        ? { model_key: modelKey, version, source_evaluation_id: sourceId }
        : { model_key: modelKey, version, source_rl_evaluation_id: sourceId };
      await apiRequest('/governance/models', { token, method: 'POST', body: JSON.stringify(payload) });
      setNotice('Candidate registered with an independent deterministic risk review.');
      await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : 'Model registration failed'); }
    finally { setBusy(false); }
  }

  async function decide(model: ModelVersion, decision: 'APPROVE' | 'REJECT') {
    setBusy(true); setError('');
    try {
      await apiRequest(`/governance/models/${model.id}/decision`, { token, method: 'POST', body: JSON.stringify({ decision, comment: `Reviewed in Model Registry: ${decision}` }) });
      setNotice(`Governance decision recorded: ${decision}.`); await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : 'Decision failed'); }
    finally { setBusy(false); }
  }

  async function transition(model: ModelVersion, action: 'promote' | 'rollback') {
    setBusy(true); setError('');
    try {
      await apiRequest(`/governance/models/${model.id}/${action}`, { token, method: 'POST' });
      setNotice(action === 'promote' ? 'Model version promoted.' : 'Model version restored through rollback.');
      await refresh();
    } catch (err) { setError(err instanceof Error ? err.message : `Model ${action} failed`); }
    finally { setBusy(false); }
  }

  async function inspect(model: ModelVersion) {
    setError(''); setSelectedRisk(null);
    try { setSelectedRisk(await apiRequest<RiskReview>(`/governance/models/${model.id}/risk-review`, { token })); }
    catch (err) { setError(err instanceof Error ? err.message : 'Unable to inspect model risk'); }
  }


  useEffect(() => {
    if (tab !== 'Approvals') return;
    const id = decisionModelId || models[0]?.id;
    if (!id) { setDecisions([]); return; }
    let live = true;
    apiRequest<Decision[]>(`/governance/models/${id}/decisions`, { token }).then(rows => { if (live) setDecisions(rows); }).catch(err => { if (live) setError(err instanceof Error ? err.message : 'Unable to load decisions'); });
    return () => { live = false; };
  }, [tab, decisionModelId, models, token]);
  useEffect(() => {
    if (tab !== 'Audit Log' || !isReviewer) return;
    let live = true;
    apiRequest<AuditEvent[]>('/audit/events?limit=100', { token }).then(rows => { if (live) setAuditEvents(rows); }).catch(err => { if (live) { setAuditEvents([]); setError(err instanceof Error ? err.message : 'Unable to load audit events'); } });
    return () => { live = false; };
  }, [tab, isReviewer, token]);

  const candidates = models.filter(model => model.state === 'CANDIDATE');
  const actions = (model: ModelVersion) => <div className="ds-row-actions">
    <button className="secondary-button" onClick={() => { void inspect(model); setTab('Reviews'); }}>Risk</button>
    {isReviewer && model.state === 'CANDIDATE' && model.created_by !== userId && <><button className="secondary-button" disabled={busy} onClick={() => void decide(model, 'APPROVE')}><BadgeCheck size={12} /> Approve</button><button className="secondary-button" disabled={busy} onClick={() => void decide(model, 'REJECT')}><XCircle size={12} /> Reject</button></>}
    {isAdmin && model.state === 'APPROVED' && <button className="secondary-button" disabled={busy} onClick={() => void transition(model, 'promote')}>Promote</button>}
    {isAdmin && model.state === 'SUPERSEDED' && <button className="secondary-button" disabled={busy} onClick={() => void transition(model, 'rollback')}>Rollback</button>}
  </div>;

  return <>
    <PageHeader title="Model Governance" subtitle="Versioned artifacts, deterministic risk gates, independent review, promotion and rollback."
      action={<button className="secondary-button" onClick={() => void refresh()} disabled={busy}><RefreshCw size={14} /> Refresh</button>} />
    {error && <p className="error-banner" role="alert">{error}</p>}{notice && <p className="success-banner">{notice}</p>}
    <section className="ds-kpis" aria-label="Governance summary">
      <Kpi icon={<GitBranch size={15} />} label="Model versions" value={String(models.length)} sub="Registered candidates and releases" />
      <Kpi icon={<ShieldCheck size={15} />} label="Awaiting review" value={String(candidates.length)} tone={candidates.length ? 'down' : 'neutral'} sub="Candidates needing a decision" />
      <Kpi icon={<BadgeCheck size={15} />} label="Approved" value={String(models.filter(m => m.state === 'APPROVED').length)} sub="Ready for promotion" />
      <Kpi icon={<BadgeCheck size={15} />} label="Promoted" value={String(models.filter(m => m.state === 'PROMOTED').length)} tone="up" sub="Selectable by the paper broker" />
    </section>
    <Tabs tabs={TABS} active={tab} onChange={setTab} />

    {tab === 'Models' && <>
      {canRegister ? <Panel title="Register evaluation as a candidate" action={<span className="tag">Candidate intake</span>}>
        <p className="muted small">Registration pins the evaluation lineage and calculates a deterministic risk decision. It does not promote the model.</p>
        <div className="experiment-form governance-form">
          <label>Evaluation family<select value={sourceType} onChange={event => { setSourceType(event.target.value as 'supervised' | 'rl'); setSourceId(''); }}><option value="supervised">Supervised ML</option><option value="rl">Reinforcement learning</option></select></label>
          <label>Evaluation<select value={sourceId} onChange={event => setSourceId(event.target.value)}><option value="">Select evaluation</option>{sources.map(item => <option key={item.id} value={item.id}>{'model_family' in item ? item.model_family : item.algorithm} · {item.id.slice(0, 8)}</option>)}</select></label>
          <label>Model key<input value={modelKey} onChange={event => setModelKey(event.target.value)} maxLength={120} /></label>
          <label>Version<input value={version} onChange={event => setVersion(event.target.value)} maxLength={64} /></label>
          <button className="primary-button" disabled={busy || !sourceId || !modelKey.trim() || !version.trim()} onClick={() => void register()}><GitBranch size={14} /> Register candidate</button>
        </div>
      </Panel> : <p className="inline-note">Model candidate registration requires the ADMIN or QUANT_RESEARCHER role. You can inspect versions and risk decisions using your read permissions.</p>}
      <Panel title="Model registry" action={<span className="tag">{models.length} versions</span>}>
        <p className="muted small">Human approval and deterministic risk PASS are mandatory before promotion.</p>
        {models.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Model</th><th>Version</th><th>Family</th><th>Status</th><th>Risk level</th><th>Artifact hash</th><th>Action</th></tr></thead><tbody>
          {models.map(model => <tr key={model.id}><td><strong>{model.model_key}</strong></td><td>{model.version}</td><td>{model.model_family}</td><td><Pill status={model.state === 'PROMOTED' ? 'APPROVED' : model.state}>{model.state}</Pill></td><td><Pill status={riskPill(model.risk_decision)}>{model.risk_decision}</Pill></td><td className="mono">{model.artifact_sha256?.slice(0, 12) ?? '—'}</td><td>{actions(model)}</td></tr>)}
        </tbody></table></div> : <EmptyState>No registered model versions yet. Complete an ML/RL evaluation and register it above.</EmptyState>}
      </Panel>
    </>}

    {tab === 'Reviews' && <>
      <Panel title="Pending reviews" action={<span className="tag">{candidates.length} candidates</span>}>
        {candidates.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Model</th><th>Version</th><th>Risk level</th><th>Action</th></tr></thead><tbody>
          {candidates.map(model => <tr key={model.id}><td><strong>{model.model_key}</strong></td><td>{model.version}</td><td><Pill status={riskPill(model.risk_decision)}>{model.risk_decision}</Pill></td><td>{actions(model)}</td></tr>)}</tbody></table></div>
          : <EmptyState>No candidates are waiting for review.</EmptyState>}
        {isReviewer && candidates.some(m => m.created_by === userId) && <p className="inline-note"><ShieldCheck size={14} /> You cannot approve a version you authored; an independent reviewer must decide.</p>}
      </Panel>
      {selectedRisk ? <Panel title="Deterministic model risk review" action={<Pill status={riskPill(selectedRisk.decision)}>{selectedRisk.decision}</Pill>}>
        <p className="inline-note"><ShieldCheck size={14} /> Policy {selectedRisk.policy_version} · Deterministic: {String(selectedRisk.deterministic)} · Override allowed: {String(selectedRisk.override_allowed)}</p>
        {selectedRisk.breaches.length + selectedRisk.warnings.length > 0
          ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Rule</th><th>Severity</th><th className="num">Observed</th><th className="num">Limit</th></tr></thead><tbody>{[...selectedRisk.breaches, ...selectedRisk.warnings].map((item, index) => <tr key={`${String(item.rule)}-${index}`}><td>{String(item.rule)}</td><td>{String(item.severity)}</td><td className="num">{String(item.observed)}</td><td className="num">{String(item.limit)}</td></tr>)}</tbody></table></div>
          : <p className="success-banner">No deterministic risk findings.</p>}
      </Panel> : <EmptyState>Choose “Risk” on a model to see its deterministic risk review here.</EmptyState>}
    </>}

    {tab === 'Approvals' && <Panel title="Approval history" action={<select className="ds-account-select" value={decisionModelId || models[0]?.id || ''} onChange={e => setDecisionModelId(e.target.value)} aria-label="Model version">{models.map(m => <option key={m.id} value={m.id}>{m.model_key} v{m.version}</option>)}</select>}>
      {decisions.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Decision</th><th>Reviewer</th><th>Comment</th><th>When</th></tr></thead><tbody>{decisions.map(d => <tr key={d.id}><td><Pill status={d.decision === 'APPROVE' ? 'APPROVED' : 'REJECTED'}>{d.decision}</Pill></td><td className="mono">{d.reviewer_user_id.slice(0, 8)}</td><td>{d.comment ?? '—'}</td><td>{new Date(d.created_at).toLocaleString()}</td></tr>)}</tbody></table></div>
        : <EmptyState>{models.length ? 'No review decisions have been recorded for this model version.' : 'Register a model version to start its approval trail.'}</EmptyState>}
    </Panel>}

    {tab === 'Audit Log' && <Panel title="Audit log" action={<span className="tag">Latest 100 events</span>}>
      {!isReviewer ? <EmptyState>The audit log is visible to Administrators and Risk Reviewers.</EmptyState>
        : auditEvents === null ? <EmptyState>Loading audit events…</EmptyState>
        : auditEvents.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>When</th><th>Action</th><th>Resource</th><th>Actor</th></tr></thead><tbody>{auditEvents.map(e => <tr key={e.id}><td>{new Date(e.created_at).toLocaleString()}</td><td>{e.action}</td><td>{e.resource_type}{e.resource_id ? <span className="mono"> {e.resource_id.slice(0, 8)}</span> : null}</td><td className="mono">{e.actor_user_id?.slice(0, 8) ?? 'system'}</td></tr>)}</tbody></table></div>
        : <EmptyState>No audit events recorded yet.</EmptyState>}
    </Panel>}

    <div className="notice"><ShieldCheck size={18} /><p><strong>Separation of duties:</strong> model authors cannot approve their own versions. Only an administrator can promote an independently approved model with a passing deterministic risk review. Rollback preserves prior decision history.</p></div>
  </>;
}

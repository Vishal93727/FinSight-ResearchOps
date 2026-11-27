import { Fragment, useEffect, useMemo, useState } from 'react';
import { RiskGuardrailsPanel } from '../components/panels';
import { Activity, AlertOctagon, ChevronDown, ChevronRight, Power, RefreshCw, ShieldCheck } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Orders', 'Positions', 'Ledger', 'Performance'] as const;
type Tab = (typeof TABS)[number];

/** Render audit rows (shape varies by record type) as a compact table of their scalar fields. */
function RecordTable({ rows, empty }: { rows: Array<Record<string, unknown>>; empty: string }) {
  if (!rows.length) return <EmptyState>{empty}</EmptyState>;
  const keys = Object.keys(rows[0]).filter(key => !['account_id', 'payload', 'details'].includes(key) && typeof rows[0][key] !== 'object').slice(0, 7);
  const show = (key: string, value: unknown) => (key.endsWith('id') ? String(value ?? '').slice(0, 10) : String(value ?? '—'));
  return <div className="table-scroll"><table className="ds-table"><thead><tr>{keys.map(key => <th key={key}>{key.replaceAll('_', ' ')}</th>)}</tr></thead><tbody>{rows.slice(0, 50).map((row, index) => <tr key={String(row.id ?? index)}>{keys.map(key => <td key={key} className={key.endsWith('id') ? 'mono' : ''}>{show(key, row[key])}</td>)}</tr>)}</tbody></table></div>;
}

type Account = { id: string; name: string; currency: string; initial_cash: string; cash_balance: string; max_gross_exposure: number; max_symbol_exposure: number; max_order_notional: string; fee_bps: number; slippage_bps: number; kill_switch: boolean };
type Model = { id: string; model_key: string; version: string; model_family: string; state: string; risk_decision: string };
type Summary = { cash_balance: string; market_value: string; equity: string; gross_exposure: string; gross_exposure_ratio: string; kill_switch: boolean; positions: Array<{ symbol: string; quantity: string; average_entry_price: string; mark_price: string; market_value: string; realized_pnl: string }>; recent_orders: Array<{ id: string; symbol: string; side: string; quantity: string; status: string; client_order_id: string }> };
const decimal = (value: string, digits = 2) => Number(value).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
type Audit = { orders: Array<Record<string, unknown>>; fills: Array<Record<string, unknown>>; ledger: Array<Record<string, unknown>>; audit_events: Array<Record<string, unknown>> };

export function PaperExecutionPage({ token, roles }: { token: string; roles: string[] }) {
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [models, setModels] = useState<Model[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState('');
  const [summary, setSummary] = useState<Summary | null>(null);
  const [audit, setAudit] = useState<Audit | null>(null);
  const [accountName, setAccountName] = useState('Research paper portfolio');
  const [initialCash, setInitialCash] = useState('100000');
  const [modelId, setModelId] = useState('');
  const [symbol, setSymbol] = useState('MSFT');
  const [side, setSide] = useState<'BUY' | 'SELL'>('BUY');
  const [quantity, setQuantity] = useState('10');
  const [referencePrice, setReferencePrice] = useState('100');
  const [reason, setReason] = useState('Risk control action');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [tab, setTab] = useState<Tab>('Orders');
  const [expanded, setExpanded] = useState<string | null>(null);
  const canCreate = roles.includes('ADMIN') || roles.includes('PORTFOLIO_ANALYST');
  const isAdmin = roles.includes('ADMIN');
  const canRiskOperate = isAdmin || roles.includes('RISK_REVIEWER');
  const canReconcile = canCreate || roles.includes('RISK_REVIEWER');
  const promotedModels = useMemo(() => models.filter(item => item.state === 'PROMOTED' && item.risk_decision === 'PASS'), [models]);

  async function refresh() {
    setBusy(true); setError('');
    try {
      const [nextAccounts, nextModels] = await Promise.all([
        apiRequest<Account[]>('/execution/accounts', { token }),
        apiRequest<Model[]>('/governance/models', { token }),
      ]);
      setAccounts(nextAccounts); setModels(nextModels);
      if (!selectedAccountId && nextAccounts.length) setSelectedAccountId(nextAccounts[0].id);
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to load paper execution workspace'); }
    finally { setBusy(false); }
  }

  async function refreshSelected(id = selectedAccountId) {
    if (!id) { setSummary(null); setAudit(null); return; }
    try {
      const [nextSummary, nextAudit] = await Promise.all([
        apiRequest<Summary>(`/execution/accounts/${id}/summary`, { token }),
        apiRequest<Audit>(`/execution/accounts/${id}/audit`, { token }),
      ]);
      setSummary(nextSummary); setAudit(nextAudit);
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to load account state'); }
  }
  useEffect(() => { void refresh(); }, [token]);
  useEffect(() => { void refreshSelected(); }, [selectedAccountId, token]);

  async function createAccount() {
    setBusy(true); setError(''); setNotice('');
    try {
      const account = await apiRequest<Account>('/execution/accounts', { token, method: 'POST', body: JSON.stringify({
        name: accountName, initial_cash: initialCash, currency: 'USD', max_gross_exposure: 1,
        max_symbol_exposure: 0.4, max_order_notional: '25000', fee_bps: 5, slippage_bps: 5,
      }) });
      setSelectedAccountId(account.id); setNotice('Paper account created. No live broker connection is used.'); await refresh(); await refreshSelected(account.id);
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not create paper account'); }
    finally { setBusy(false); }
  }

  async function submitOrder() {
    if (!selectedAccountId) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await apiRequest<{ id: string; status: string; rejection_reason: string | null }>(`/execution/accounts/${selectedAccountId}/orders`, {
        token, method: 'POST',
        body: JSON.stringify({ client_order_id: `paper-${crypto.randomUUID()}`, model_version_id: modelId,
          symbol: symbol.toUpperCase(), side, quantity, simulation_reference_price: referencePrice }),
      });
      setNotice(`Paper order ${result.status.toLowerCase()}: ${result.id}${result.rejection_reason ? ` · ${result.rejection_reason}` : ''}`);
      await refreshSelected();
    } catch (err) { setError(err instanceof Error ? err.message : 'Paper order failed'); }
    finally { setBusy(false); }
  }

  async function setKillSwitch(active: boolean) {
    if (!selectedAccountId) return;
    setBusy(true); setError(''); setNotice('');
    try {
      await apiRequest(`/execution/accounts/${selectedAccountId}/kill-switch`, { token, method: 'POST', body: JSON.stringify({ active, reason }) });
      setNotice(active ? 'Kill switch activated. New orders will be rejected.' : 'Kill switch deactivated by administrator.');
      await refresh(); await refreshSelected();
    } catch (err) { setError(err instanceof Error ? err.message : 'Kill-switch update failed'); }
    finally { setBusy(false); }
  }

  async function reconcile(repair: boolean) {
    if (!selectedAccountId) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await apiRequest<{ consistent: boolean; repaired: boolean; discrepancies: unknown[] }>(`/execution/accounts/${selectedAccountId}/reconcile`, {
        token, method: 'POST', body: JSON.stringify({ repair }),
      });
      setNotice(`Reconciliation ${result.consistent ? 'consistent' : 'found discrepancies'}${result.repaired ? ' · repaired by administrator' : ''}. Findings: ${result.discrepancies.length}`);
      await refreshSelected();
    } catch (err) { setError(err instanceof Error ? err.message : 'Reconciliation failed'); }
    finally { setBusy(false); }
  }


  const account = accounts.find(item => item.id === selectedAccountId);
  const equity = summary ? Number(summary.equity) : 0;
  const pnl = summary && account ? equity - Number(account.initial_cash) : 0;
  const pnlPct = account && Number(account.initial_cash) > 0 ? (pnl / Number(account.initial_cash)) * 100 : 0;
  const signed = (value: number, digits = 2) => `${value >= 0 ? '+' : '−'}${Math.abs(value).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
  const tone = (value: number) => (value > 0 ? 'up' : value < 0 ? 'down' : 'neutral');
  const orderPrice = Number(referencePrice) || 0;
  const estimatedCost = (Number(quantity) || 0) * orderPrice;
  const halted = Boolean(summary?.kill_switch || account?.kill_switch);

  return <>
    <PageHeader title="Paper Execution" subtitle="Simulate trades from promoted models, track performance and reconcile the paper ledger."
      action={<div className="ds-actions">
        <select className="ds-account-select" value={selectedAccountId} onChange={e => setSelectedAccountId(e.target.value)} aria-label="Paper account"><option value="">Select account</option>{accounts.map(item => <option key={item.id} value={item.id}>{item.name} · {item.currency}</option>)}</select>
        <button className="secondary-button" onClick={() => { void refresh(); void refreshSelected(); }} disabled={busy}><RefreshCw size={14} /> Refresh</button>
        {summary && canRiskOperate && !halted && <button className="ds-kill" disabled={busy} onClick={() => void setKillSwitch(true)}><Power size={14} /> Kill Switch</button>}
        {summary && isAdmin && halted && <button className="ds-kill is-on" disabled={busy} onClick={() => void setKillSwitch(false)}><Power size={14} /> Resume trading</button>}
      </div>} />
    {error && <p className="error-banner" role="alert">{error}</p>}{notice && <p className="success-banner">{notice}</p>}

    {!accounts.length && <Panel title="Create your first paper account" action={<span className="tag">USD · simulation only</span>}>
      {canCreate
        ? <div className="catalogue-form"><label>Account name<input value={accountName} onChange={e => setAccountName(e.target.value)} /></label><label>Starting cash<input type="number" min="1" value={initialCash} onChange={e => setInitialCash(e.target.value)} /></label><button className="primary-button" disabled={busy || !accountName.trim()} onClick={() => void createAccount()}>Create paper account</button></div>
        : <EmptyState>No paper account exists yet. A Portfolio Analyst or Admin must create one.</EmptyState>}
    </Panel>}

    {summary && account && <div className="ds-trade-layout">
      <aside className="ds-panel ds-watchlist" aria-label="Holdings">
        <header><h2>Holdings</h2><span className="tag">{summary.positions.length}</span></header>
        <div className="ds-watch-head"><span>Symbol</span><span>Mark</span><span>Qty</span></div>
        {summary.positions.length ? summary.positions.map(pos => <button type="button" key={pos.symbol} className="ds-watch-row" onClick={() => { setSymbol(pos.symbol); setReferencePrice(Number(pos.mark_price).toString()); }} title="Load into the order ticket">
          <strong>{pos.symbol}</strong><span className="num">{decimal(pos.mark_price)}</span><span className="num muted">{decimal(pos.quantity, 0)}</span></button>)
          : <EmptyState>No open positions.</EmptyState>}
        {canCreate && accounts.length > 0 && <details className="ds-new-account"><summary>New paper account</summary>
          <div className="catalogue-form"><label>Name<input value={accountName} onChange={e => setAccountName(e.target.value)} /></label><label>Starting cash<input type="number" min="1" value={initialCash} onChange={e => setInitialCash(e.target.value)} /></label><button className="secondary-button" disabled={busy || !accountName.trim()} onClick={() => void createAccount()}>Create</button></div></details>}
      </aside>

      <div className="ds-trade-main">
        <Panel title="Account overview" action={<div className="ds-actions"><Pill status={halted ? 'REJECTED' : 'OK'}>{halted ? 'Orders halted' : 'Trading enabled'}</Pill><strong className={`ds-pnl ${tone(pnl)}`}>P/L {signed(pnl)} ({signed(pnlPct)}%)</strong></div>}>
          <div className="ds-kpis ds-kpis-flat">
            <Kpi label="Total equity" value={decimal(summary.equity)} sub="Cash and positions" />
            <Kpi label="Cash balance" value={decimal(summary.cash_balance)} sub="Available paper cash" />
            <Kpi label="Market value" value={decimal(summary.market_value)} sub="Marked positions" />
            <Kpi label="Gross exposure" value={`${(Number(summary.gross_exposure_ratio) * 100).toFixed(2)}%`} sub={`Limit ${(account.max_gross_exposure * 100).toFixed(0)}%`} />
          </div>
        </Panel>
        <Tabs tabs={TABS} active={tab} onChange={setTab} />
        {tab === 'Orders' && <Panel title="Orders"><RecordTable rows={audit?.orders ?? []} empty="No orders yet. Submit a simulated order from the ticket." />
          {audit && <p className="inline-note"><Activity size={14} /> {audit.fills.length} fills · {audit.ledger.length} ledger entries · {audit.audit_events.length} audit events</p>}</Panel>}
        {tab === 'Positions' && <Panel title="Positions">
          {summary.positions.length ? <div className="table-scroll"><table className="ds-table"><thead><tr><th /><th>Symbol</th><th className="num">Qty</th><th className="num">Avg cost</th><th className="num">Price</th><th className="num">Value</th><th className="num">Unreal. P/L</th></tr></thead><tbody>
            {summary.positions.map(pos => { const qty = Number(pos.quantity); const unreal = (Number(pos.mark_price) - Number(pos.average_entry_price)) * qty; const pct = Number(pos.average_entry_price) ? (Number(pos.mark_price) / Number(pos.average_entry_price) - 1) * 100 : 0; const open = expanded === pos.symbol; return <Fragment key={pos.symbol}>
              <tr><td><button type="button" className="ds-expander" aria-expanded={open} aria-label={`${open ? 'Collapse' : 'Expand'} ${pos.symbol}`} onClick={() => setExpanded(open ? null : pos.symbol)}>{open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</button></td><td><strong>{pos.symbol}</strong></td><td className="num">{decimal(pos.quantity, 0)}</td><td className="num">{decimal(pos.average_entry_price)}</td><td className="num">{decimal(pos.mark_price)}</td><td className="num">{decimal(pos.market_value)}</td><td className={`num ${unreal >= 0 ? 'pos' : 'neg'}`}>{signed(unreal)} <small>({signed(pct)}%)</small></td></tr>
              {open && <tr className="ds-detail-row"><td /><td colSpan={6}><div className="ds-breakdown"><div><small>Total cost basis</small><strong>{decimal(String(Number(pos.average_entry_price) * qty))}</strong></div><div><small>Current value</small><strong>{decimal(pos.market_value)}</strong></div><div><small>Realized P/L</small><strong>{decimal(pos.realized_pnl)}</strong></div><div><small>Share of equity</small><strong>{equity > 0 ? ((Math.abs(Number(pos.market_value)) / equity) * 100).toFixed(1) : '0.0'}%</strong></div></div></td></tr>}
            </Fragment>; })}</tbody></table></div> : <EmptyState>No open positions.</EmptyState>}</Panel>}
        {tab === 'Ledger' && <Panel title="Ledger and fills">
          <h3 className="ds-subhead">Fills</h3><RecordTable rows={audit?.fills ?? []} empty="No fills yet." />
          <h3 className="ds-subhead">Ledger entries</h3><RecordTable rows={audit?.ledger ?? []} empty="No ledger entries yet." />
          <h3 className="ds-subhead">Audit events</h3><RecordTable rows={audit?.audit_events ?? []} empty="No audit events yet." />
        </Panel>}
        {tab === 'Performance' && <>
          <RiskGuardrailsPanel account={account} summary={summary} />
          <Panel title="Risk operations" action={<ShieldCheck size={18} />}>
            <p className="muted small">The kill switch overrides every model signal. Only administrators may resume trading or repair ledger records.</p>
            <div className="catalogue-form">{(canRiskOperate || canReconcile) && <label>Action reason<input value={reason} onChange={e => setReason(e.target.value)} /></label>}
              {canRiskOperate && <button className="secondary-button" disabled={busy || summary.kill_switch} onClick={() => void setKillSwitch(true)}>Activate kill switch</button>}
              {isAdmin && <button className="secondary-button" disabled={busy || !summary.kill_switch} onClick={() => void setKillSwitch(false)}>Deactivate kill switch</button>}
              {canReconcile && <button className="secondary-button" disabled={busy} onClick={() => void reconcile(false)}>Reconcile ledger</button>}
              {isAdmin && <button className="secondary-button" disabled={busy} onClick={() => void reconcile(true)}>Repair from fill history</button>}</div>
            <p className="inline-note"><AlertOctagon size={14} /> Kill switch: <strong>{halted ? 'ACTIVE · ORDERS HALTED' : 'inactive'}</strong></p>
          </Panel>
        </>}
      </div>

      <aside className="ds-panel ds-ticket" aria-label="Order ticket">
        <header><h2>Trade {symbol || '—'}</h2><span className="tag">Paper broker</span></header>
        {canCreate ? <>
          <label>Promoted model<select value={modelId} onChange={e => setModelId(e.target.value)}><option value="">Select model version</option>{promotedModels.map(model => <option key={model.id} value={model.id}>{model.model_key} v{model.version} · {model.model_family}</option>)}</select></label>
          {!promotedModels.length && <p className="auth-hint">No promoted, risk-passing model exists yet. Promote one in Model Governance to enable orders.</p>}
          <label>Symbol<input value={symbol} onChange={e => setSymbol(e.target.value.toUpperCase())} /></label>
          <div className="ds-side-toggle" role="group" aria-label="Side"><button type="button" className={side === 'BUY' ? 'on buy' : ''} onClick={() => setSide('BUY')}>Buy</button><button type="button" className={side === 'SELL' ? 'on sell' : ''} onClick={() => setSide('SELL')}>Sell</button></div>
          <label>Quantity<input type="number" min="0.00000001" step="any" value={quantity} onChange={e => setQuantity(e.target.value)} /></label>
          <label>Simulation reference price<input type="number" min="0.00000001" step="any" value={referencePrice} onChange={e => setReferencePrice(e.target.value)} /></label>
          <p className="ds-note">Reference price is an explicit simulation input, not a live quote. Fees {account.fee_bps} bps, slippage {account.slippage_bps} bps.</p>
          <div className="ds-est"><span>Estimated cost</span><strong>{estimatedCost.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong></div>
          <button className={`ds-submit ${side === 'BUY' ? 'buy' : 'sell'}`} disabled={busy || !modelId || !symbol.trim() || halted || estimatedCost <= 0} onClick={() => void submitOrder()}>{side === 'BUY' ? 'Buy' : 'Sell'} {symbol || ''} (paper)</button>
          {halted && <p className="error-banner">Kill switch is active: new orders are rejected.</p>}
        </> : <EmptyState>Order entry requires the Portfolio Analyst or Admin role.</EmptyState>}
      </aside>
    </div>}

    {accounts.length > 0 && !summary && !error && <EmptyState>Select a paper account to see its portfolio.</EmptyState>}
    <div className="notice"><ShieldCheck size={18} /><p><strong>No live-money path exists.</strong> These endpoints only create internal paper orders and simulated fills from a user-entered reference price with configured fee/slippage assumptions. There is no live broker adapter or order endpoint.</p></div>
  </>;
}

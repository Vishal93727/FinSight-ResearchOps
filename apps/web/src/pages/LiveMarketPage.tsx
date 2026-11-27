import { useState, type FormEvent } from 'react';
import { Activity, RefreshCw, Search } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { errorText, num, when } from '../lib/agentic';
import { LineChart } from '../components/charts';
import { EmptyState, Kpi, PageHeader, Panel, Pill, Tabs } from '../components/ui';

const TABS = ['Market', 'News', 'Company', 'Macro', 'Outcome check'] as const;
type Tab = (typeof TABS)[number];
type Health = { checked_at: string; providers: Record<string, { configured: boolean; reachable: boolean | null; latency_ms?: number; error: string | null }>; llm: { configured: boolean } };
type Quote = { symbol: string; price: number; as_of: string; resolution: string; previous_close: number | null; volume: number | null; provider: string; freshness_issue: { message: string } | null; usable_for_paper_pricing: boolean; checked_at: string };
type Bars = { provider: string; bars: { date: string; close: number }[]; quality_issues: { message?: string; code?: string }[] };
type Indicators = { indicators: Record<string, unknown>; provider: string; quality_issues: unknown[] };
type MarketStatus = { is_open: boolean; reason?: string; session?: string; next_open?: string; [k: string]: unknown };
type News = { title: string; url: string; source: string; published_at: string; summary: string; provider: string; sentiment: number | null; event_labels: string[]; source_tier: number };
type Filing = { accession: string; form: string; filing_date: string; url: string };
type Company = { cik: string; name: string; symbol: string; filings: Filing[] };
type Facts = { facts: Record<string, Record<string, number>>; point_in_time: string };
type Fundamentals = { income_statement: Facts; balance_sheet: Facts; cash_flow: Facts; growth: Record<string, unknown>; ratios: Record<string, unknown> };
type Series = { series_id: string; observations: { date: string; value: number | null; vintage: string | null }[]; vintage_note: string; changes: Record<string, unknown> };
type Outcome = { symbol: string; forecast_date: string; realised_date: string; realised_return: number; benchmark_return: number | null; provider: string };

const pct = (v: number | null | undefined) => (v === null || v === undefined ? '—' : `${(v * 100).toFixed(2)}%`);

export function LiveMarketPage({ token }: { token: string }) {
  const [tab, setTab] = useState<Tab>('Market');
  const [symbol, setSymbol] = useState('');
  const [active, setActive] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [health, setHealth] = useState<Health | null>(null);
  const [status, setStatus] = useState<MarketStatus | null>(null);
  const [quote, setQuote] = useState<Quote | null>(null);
  const [bars, setBars] = useState<Bars | null>(null);
  const [ind, setInd] = useState<Indicators | null>(null);
  const [news, setNews] = useState<News[] | null>(null);
  const [company, setCompany] = useState<Company | null>(null);
  const [fund, setFund] = useState<Fundamentals | null>(null);
  const [earn, setEarn] = useState<Record<string, unknown> | null>(null);
  const [macroId, setMacroId] = useState('CPIAUCSL');
  const [series, setSeries] = useState<Series | null>(null);
  const [yields, setYields] = useState<Record<string, unknown> | null>(null);
  const [calendar, setCalendar] = useState<Record<string, unknown>[] | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [fd, setFd] = useState({ date: '', horizon: '5', benchmark: 'SPY' });

  /** Each call reports its own failure; a provider outage shows as an error, never as placeholder numbers. */
  async function guarded<T>(fn: () => Promise<T>, set: (v: T | null) => void) {
    try { set(await fn()); } catch (err) { set(null); setError(prev => (prev ? `${prev} · ` : '') + errorText(err)); }
  }
  const get = <T,>(path: string) => () => apiRequest<T>(path, { token });

  async function probe() {
    setBusy(true); setError('');
    await guarded(get<Health>('/market-data/health'), setHealth);
    await guarded(get<MarketStatus>('/market-data/status'), setStatus);
    setBusy(false);
  }
  async function load(event: FormEvent) {
    event.preventDefault();
    const s = symbol.trim().toUpperCase();
    if (!s) return;
    setActive(s); setBusy(true); setError('');
    setQuote(null); setBars(null); setInd(null); setNews(null); setCompany(null); setFund(null); setEarn(null); setOutcome(null);
    await Promise.all([
      guarded(get<Quote>(`/market-data/quote/${s}`), setQuote), guarded(get<Bars>(`/market-data/bars/${s}?days=180`), setBars), guarded(get<Indicators>(`/market-data/indicators/${s}`), setInd),
      guarded(get<News[]>(`/news/${s}?limit=20`), setNews), guarded(get<Company>(`/companies/${s}`), setCompany), guarded(get<Fundamentals>(`/companies/${s}/fundamentals`), setFund),
      guarded(get<Record<string, unknown>>(`/companies/${s}/earnings`), setEarn),
    ]);
    setBusy(false);
  }
  async function loadMacro(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    await Promise.all([guarded(get<Series>(`/macro/series/${macroId.trim().toUpperCase()}`), setSeries), guarded(get<Record<string, unknown>>('/macro/yields'), setYields), guarded(get<Record<string, unknown>[]>('/macro/calendar'), setCalendar)]);
    setBusy(false);
  }
  async function checkOutcome(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    await guarded(get<Outcome>(`/outcomes/market-outcome?symbol=${active}&forecast_date=${fd.date}&horizon_sessions=${fd.horizon}&benchmark=${fd.benchmark}`), setOutcome);
    setBusy(false);
  }

  const closes = bars?.bars.map(b => b.close) ?? [];
  const statements: [string, Facts | undefined][] = [['Income statement', fund?.income_statement], ['Balance sheet', fund?.balance_sheet], ['Cash flow', fund?.cash_flow]];

  return (
    <>
      <PageHeader title="Live Market Data" subtitle="Provider data only. If a provider is missing or down, this page says so; it never shows demo prices."
        action={<button className="secondary-button" disabled={busy} onClick={() => void probe()}><Activity size={14} /> Probe providers</button>} />
      {error && <p className="error-banner" role="alert">{error}</p>}
      {(health || status) && <Panel title="Provider health" action={<small className="muted">{health ? `checked ${when(health.checked_at)}` : ''}</small>}>
        <div className="ds-kpis ds-kpis-flat">
          {health && Object.entries(health.providers).map(([name, p]) => <Kpi key={name} label={name.replaceAll('_', ' ')} value={!p.configured ? 'Not configured' : p.reachable ? 'Reachable' : 'Failing'} tone={p.reachable ? 'up' : 'down'} sub={p.error ?? (p.latency_ms !== undefined ? `${p.latency_ms} ms` : undefined)} />)}
          {health && <Kpi label="LLM" value={health.llm.configured ? 'Configured' : 'Not configured'} />}
          {status && <Kpi label="US market" value={status.is_open ? 'Open' : 'Closed'} sub={status.reason ?? status.session} />}
        </div><p className="ds-note">Reachability only; it does not certify data quality or licensing.</p></Panel>}

      <form className="ds-filter-bar" onSubmit={e => void load(e)}>
        <div className="ds-search"><Search size={14} /><input value={symbol} onChange={e => setSymbol(e.target.value)} placeholder="Symbol, e.g. MSFT" aria-label="Symbol" maxLength={16} /></div>
        <button className="primary-button" disabled={busy || !symbol.trim()}><RefreshCw size={14} /> Load</button>
      </form>
      <Tabs tabs={TABS} active={tab} onChange={setTab} />

      {tab === 'Market' && (!active ? <EmptyState>Enter a symbol to fetch a quote and 180 days of bars.</EmptyState> : <>
        <div className="ds-kpis ds-kpis-flat">
          <Kpi label={`${active} price`} value={quote ? num(quote.price) : '—'} sub={quote ? `${quote.provider} · ${quote.resolution.replace('_', ' ')} · as of ${when(quote.as_of)}` : 'unavailable'} />
          <Kpi label="Previous close" value={quote ? num(quote.previous_close) : '—'} />
          <Kpi label="Quote quality" value={quote ? (quote.usable_for_paper_pricing ? 'Fresh' : 'Not usable') : '—'} tone={quote?.usable_for_paper_pricing ? 'up' : 'down'} sub={quote?.freshness_issue?.message} />
        </div>
        {closes.length > 1 && <Panel title="Daily close (180 days)"><LineChart labels={bars!.bars.map(b => b.date)} series={[{ name: active, color: '#4cc9f0', values: closes }]} ariaLabel={`${active} daily close`} /></Panel>}
        {bars?.quality_issues.length ? <p className="inline-note">Data-quality flags: {bars.quality_issues.map(i => i.message ?? i.code).join('; ')}</p> : null}
        {ind && <Panel title="Technical indicators" action={<small className="muted">{ind.provider} · descriptive, not predictive</small>}><div className="ds-kpis ds-kpis-flat">
          {Object.entries(ind.indicators).filter(([, v]) => typeof v === 'number' || v === null).map(([k, v]) => <Kpi key={k} label={k.replaceAll('_', ' ')} value={typeof v === 'number' ? num(v, 3) : '—'} />)}</div></Panel>}
      </>)}

      {tab === 'News' && (news ? (news.length ? <Panel title={`News · ${active}`}><ul className="ds-activity">{news.map(n => <li key={n.url}><div><a href={n.url} target="_blank" rel="noreferrer"><strong>{n.title}</strong></a>
        <div className="ds-cell-note">{n.source} · {n.provider} · {when(n.published_at)} · source tier {n.source_tier}{n.sentiment !== null ? ` · provider sentiment ${n.sentiment.toFixed(2)}` : ''}</div>
        {n.event_labels.length > 0 && <div>{n.event_labels.map(l => <span key={l} className="tag">{l.replaceAll('_', ' ')}</span>)}</div>}</div></li>)}</ul>
        <p className="ds-note">Event labels use keyword rules (keyword_rule_v1); sentiment, where shown, is the provider's own score.</p></Panel> : <EmptyState>No news items returned.</EmptyState>) : <EmptyState>{active ? 'News unavailable (see the error above) or still loading.' : 'Enter a symbol first.'}</EmptyState>)}

      {tab === 'Company' && (company ? <>
        <Panel title={`${company.name} · CIK ${company.cik}`}>
          <div className="table-scroll"><table className="ds-table"><thead><tr><th>Form</th><th>Filed</th><th>Accession</th><th /></tr></thead><tbody>
            {(company.filings ?? []).map(f => <tr key={f.accession}><td>{f.form}</td><td>{f.filing_date.slice(0, 10)}</td><td><code>{f.accession}</code></td><td><a href={f.url} target="_blank" rel="noreferrer">SEC</a></td></tr>)}</tbody></table></div>
        </Panel>
        {fund && <Panel title="Fundamentals (SEC XBRL, as filed)">
          {statements.map(([title, facts]) => facts && <div key={title}><h3 className="ds-subhead">{title}</h3><div className="table-scroll"><table className="ds-table"><thead><tr><th>Item</th><th>Latest</th><th>Period end</th></tr></thead><tbody>
            {Object.entries(facts.facts).map(([k, v]) => { const dates = Object.keys(v).sort(); const last = dates[dates.length - 1]; return <tr key={k}><td>{k.replaceAll('_', ' ')}</td><td className="num">{last ? num(v[last], 2) : '—'}</td><td>{last ?? '—'}</td></tr>; })}</tbody></table></div></div>)}
          <h3 className="ds-subhead">Ratios</h3><div className="ds-kpis ds-kpis-flat">{Object.entries(fund.ratios).filter(([, v]) => typeof v === 'number').map(([k, v]) => <Kpi key={k} label={k.replaceAll('_', ' ')} value={num(v as number, 3)} />)}</div>
          {typeof fund.ratios.note === 'string' && <p className="ds-note">{fund.ratios.note}</p>}
        </Panel>}
        {earn && <Panel title="Earnings"><pre className="ds-note">{JSON.stringify(earn, null, 1).slice(0, 2500)}</pre></Panel>}
      </> : <EmptyState>{active ? 'Company data unavailable (check the SEC contact setting) or still loading.' : 'Enter a symbol first.'}</EmptyState>)}

      {tab === 'Macro' && <>
        <form className="ds-filter-bar" onSubmit={e => void loadMacro(e)}><div className="ds-search"><input value={macroId} onChange={e => setMacroId(e.target.value)} aria-label="FRED series id" placeholder="FRED series, e.g. CPIAUCSL" /></div><button className="primary-button" disabled={busy}>Load FRED data</button></form>
        {series && <Panel title={series.series_id} action={<small className="muted">{series.vintage_note}</small>}>
          <LineChart labels={series.observations.map(o => o.date)} series={[{ name: series.series_id, color: '#7bd88f', values: series.observations.map(o => o.value) }]} ariaLabel={series.series_id} />
          <p className="ds-note">Changes: {JSON.stringify(series.changes)}</p></Panel>}
        {yields && <Panel title="Treasury yields"><pre className="ds-note">{JSON.stringify(yields, null, 1)}</pre></Panel>}
        {calendar && <Panel title="Release calendar (next 30 days)">{calendar.length ? <pre className="ds-note">{JSON.stringify(calendar.slice(0, 30), null, 1)}</pre> : <EmptyState>No scheduled releases returned.</EmptyState>}</Panel>}
        {!series && !yields && <EmptyState>Needs a FRED key. Values are shown as known at the time (ALFRED vintages), not as later revised.</EmptyState>}
      </>}

      {tab === 'Outcome check' && <Panel title="Realised market outcome" action={<small className="muted">from provider bars · helps fill Feedback &amp; Monitoring</small>}>
        {!active ? <EmptyState>Load a symbol first.</EmptyState> : <form className="ag-form" onSubmit={e => void checkOutcome(e)}>
          <label>Forecast date<input type="date" required value={fd.date} onChange={e => setFd({ ...fd, date: e.target.value })} /></label>
          <label>Horizon (sessions)<input type="number" min={1} max={60} value={fd.horizon} onChange={e => setFd({ ...fd, horizon: e.target.value })} /></label>
          <label>Benchmark<input value={fd.benchmark} onChange={e => setFd({ ...fd, benchmark: e.target.value.toUpperCase() })} /></label>
          <button className="primary-button" disabled={busy}>Compute for {active}</button></form>}
        {outcome && <div className="ds-kpis ds-kpis-flat"><Kpi label="Realised return" value={pct(outcome.realised_return)} sub={`${outcome.forecast_date} → ${outcome.realised_date}`} /><Kpi label="Benchmark" value={pct(outcome.benchmark_return)} /><Kpi label="Source" value={outcome.provider} /></div>}
        <p className="ds-note">This computes a number from provider bars. It does not record an outcome; use Feedback &amp; Monitoring for that.</p>
      </Panel>}
      {tab !== 'Outcome check' && tab !== 'Macro' && health && !health.providers.market_data?.configured && <p className="inline-note"><Pill status="PENDING">No market provider</Pill> Set ALPHAVANTAGE_API_KEY and/or POLYGON_API_KEY to enable quotes and bars.</p>}
    </>
  );
}

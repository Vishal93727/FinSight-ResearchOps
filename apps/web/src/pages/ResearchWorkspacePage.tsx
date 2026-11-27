import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { BookMarked, Database, FileSearch, FileText, Lightbulb, Plus, Search, UploadCloud } from 'lucide-react';
import { apiRequest } from '../lib/api';
import { EmptyState, PageHeader, Panel, Pill, Tabs } from '../components/ui';

type SECResult = { cik: string; company_name: string; filings_count: number; payload_sha256: string };
type Snapshot = { id: string; instrument_symbol: string; row_count: number; sha256: string; created_at?: string; manifest: Record<string, unknown> };
type ResearchDocument = { id: string; title: string; filename: string; media_type: string; source_type: string; chunk_count: number; character_count: number; status: string; created_at: string };
type Hypothesis = { id: string; title: string; symbol: string; thesis: string; status: string; version: number; created_at: string };
type Report = { id: string; query: string; status: string; evidence_verified: boolean; created_at: string };

const TABS = ['Data Sources', 'Documents', 'Hypotheses', 'Saved'] as const;
type Tab = (typeof TABS)[number];

export function ResearchWorkspacePage({ token, onNavigate }: { token: string; onNavigate?: (page: string) => void }) {
  const [tab, setTab] = useState<Tab>('Data Sources');
  const [cik, setCik] = useState('');
  const [secResult, setSecResult] = useState<SECResult | null>(null);
  const [symbol, setSymbol] = useState('');
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [documents, setDocuments] = useState<ResearchDocument[]>([]);
  const [hypotheses, setHypotheses] = useState<Hypothesis[]>([]);
  const [reports, setReports] = useState<Report[]>([]);
  const [search, setSearch] = useState('');
  const [sourceFilter, setSourceFilter] = useState('ALL');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function loadAll() {
    const [snaps, docs, hyps, reps] = await Promise.all([
      apiRequest<Snapshot[]>('/data/snapshots', { token }).catch(() => [] as Snapshot[]),
      apiRequest<ResearchDocument[]>('/documents', { token }).catch(() => [] as ResearchDocument[]),
      apiRequest<Hypothesis[]>('/research/hypotheses', { token }).catch(() => [] as Hypothesis[]),
      apiRequest<Report[]>('/research/reports', { token }).catch(() => [] as Report[]),
    ]);
    setSnapshots(snaps); setDocuments(docs); setHypotheses(hyps); setReports(reps);
  }
  useEffect(() => { void loadAll(); }, [token]);

  async function submitSEC(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setSecResult(null);
    try { setSecResult(await apiRequest<SECResult>(`/data/ingestions/sec/${encodeURIComponent(cik)}`, { method: 'POST', token })); }
    catch (err) { setError(err instanceof Error ? err.message : 'SEC ingestion failed'); }
    finally { setBusy(false); }
  }

  async function submitCSV(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(''); setSnapshot(null);
    if (!csvFile) { setError('Choose a CSV file first.'); setBusy(false); return; }
    try {
      const form = new FormData();
      form.append('symbol', symbol.trim().toUpperCase());
      form.append('interval', '1d');
      form.append('adjustment_policy', 'provider_defined');
      form.append('file', csvFile);
      setSnapshot(await apiRequest<Snapshot>('/data/ingestions/market/csv', { method: 'POST', token, body: form }));
      void loadAll();
    } catch (err) { setError(err instanceof Error ? err.message : 'Market-data ingestion failed'); }
    finally { setBusy(false); }
  }

  const sourceTypes = useMemo(() => ['ALL', ...Array.from(new Set(documents.map(d => d.source_type)))], [documents]);
  const filteredDocs = useMemo(() => {
    const q = search.trim().toLowerCase();
    return documents.filter(d => (sourceFilter === 'ALL' || d.source_type === sourceFilter) && (!q || `${d.title} ${d.filename} ${d.source_type}`.toLowerCase().includes(q)));
  }, [documents, search, sourceFilter]);

  return <>
    <PageHeader title="Research Workspace" subtitle="Explore market data, manage documents and build research hypotheses."
      action={<button type="button" className="primary-button" onClick={() => onNavigate?.('intelligence')}><Plus size={15} /> New Research</button>} />
    {error && <p className="error-banner" role="alert">{error}</p>}
    <Tabs tabs={TABS} active={tab} onChange={setTab} />

    {tab === 'Data Sources' && <>
      <section className="ds-source-cards" aria-label="Data sources">
        <button type="button" className="ds-source-card" onClick={() => document.getElementById('sec-form')?.scrollIntoView({ behavior: 'smooth' })}><i><FileSearch size={20} /></i><strong>SEC Filings</strong><small>EDGAR company submissions</small></button>
        <button type="button" className="ds-source-card" onClick={() => document.getElementById('csv-form')?.scrollIntoView({ behavior: 'smooth' })}><i><Database size={20} /></i><strong>Market Data</strong><small>{snapshots.length} OHLCV snapshots</small></button>
        <button type="button" className="ds-source-card" onClick={() => setTab('Documents')}><i><FileText size={20} /></i><strong>Research Papers</strong><small>{documents.length} documents</small></button>
        <button type="button" className="ds-source-card" onClick={() => setTab('Hypotheses')}><i><Lightbulb size={20} /></i><strong>Hypotheses</strong><small>{hypotheses.length} tracked</small></button>
      </section>
      <div className="panel-grid research-grid">
        <section className="panel research-panel" id="sec-form"><div className="section-icon"><FileSearch /></div><h3>SEC EDGAR company submissions</h3><p className="muted">Retrieve public submissions metadata using a 1–10 digit Central Index Key (CIK). The payload hash and ingestion time are retained.</p>
          <form className="inline-form" onSubmit={submitSEC}><label>Company CIK<input value={cik} onChange={e => setCik(e.target.value)} required inputMode="numeric" pattern="[0-9]{1,10}" placeholder="e.g. 0000320193" /></label><button className="primary-button" disabled={busy || !cik.trim()}><Search size={16} /> Retrieve</button></form>
          {secResult && <div className="result-card"><strong>{secResult.company_name}</strong><span>CIK {secResult.cik}</span><span>{secResult.filings_count} recent filing metadata entries</span><small className="mono">SHA-256: {secResult.payload_sha256}</small></div>}
        </section>
        <section className="panel research-panel" id="csv-form"><div className="section-icon"><UploadCloud /></div><h3>Historical OHLCV CSV ingestion</h3><p className="muted">Upload a CSV containing <code>date, open, high, low, close, volume</code>. The API validates bars and stores an immutable, content-hashed Parquet snapshot.</p>
          <form className="upload-form" onSubmit={submitCSV}><label>Instrument symbol<input value={symbol} onChange={e => setSymbol(e.target.value)} required placeholder="MSFT" /></label><label>CSV file<input type="file" accept=".csv,text/csv" onChange={e => setCsvFile(e.target.files?.[0] ?? null)} required /></label><button className="primary-button" disabled={busy || !symbol.trim() || !csvFile}><UploadCloud size={16} /> {busy ? 'Ingesting…' : 'Create data snapshot'}</button></form>
          {snapshot && <div className="result-card"><strong>{snapshot.instrument_symbol} snapshot created</strong><span>{snapshot.row_count} market bars saved</span><small className="mono">SHA-256: {snapshot.sha256}</small></div>}
        </section>
      </div>
      <Panel title="Recent data snapshots" action={<span className="tag">{snapshots.length} stored</span>}>
        {snapshots.length
          ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Instrument</th><th className="num">Rows</th><th>SHA-256</th></tr></thead><tbody>{snapshots.slice(0, 8).map(s => <tr key={s.id}><td>{s.instrument_symbol}</td><td className="num">{s.row_count}</td><td className="mono">{s.sha256.slice(0, 16)}…</td></tr>)}</tbody></table></div>
          : <EmptyState>No snapshots yet. Upload an OHLCV CSV above to create the first immutable dataset.</EmptyState>}
      </Panel>
    </>}

    {tab === 'Documents' && <Panel title="Research documents" action={<button type="button" className="secondary-button" onClick={() => onNavigate?.('intelligence')}><UploadCloud size={14} /> Upload in Research Intelligence</button>}>
      <div className="ds-filter-bar">
        <label className="ds-search"><Search size={15} aria-hidden="true" /><input value={search} onChange={e => setSearch(e.target.value)} placeholder="Search documents…" aria-label="Search documents" /></label>
        <select value={sourceFilter} onChange={e => setSourceFilter(e.target.value)} aria-label="Filter by source">{sourceTypes.map(t => <option key={t} value={t}>{t === 'ALL' ? 'All sources' : t.replaceAll('_', ' ')}</option>)}</select>
      </div>
      {filteredDocs.length
        ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Title</th><th>Source</th><th className="num">Chunks</th><th>Status</th><th>Added</th></tr></thead><tbody>{filteredDocs.map(d => <tr key={d.id}><td><strong>{d.title}</strong><div className="mono">{d.filename}</div></td><td>{d.source_type.replaceAll('_', ' ')}</td><td className="num">{d.chunk_count}</td><td><Pill status={d.status} /></td><td>{new Date(d.created_at).toLocaleDateString()}</td></tr>)}</tbody></table></div>
        : <EmptyState>{documents.length ? 'No documents match your search.' : 'No documents yet. Upload filings, papers or notes in Research Intelligence to build your evidence library.'}</EmptyState>}
    </Panel>}

    {tab === 'Hypotheses' && <Panel title="Research hypotheses" action={<button type="button" className="secondary-button" onClick={() => onNavigate?.('experiments')}><Plus size={14} /> Create in Experiment Lab</button>}>
      {hypotheses.length
        ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Hypothesis</th><th>Symbol</th><th>Status</th><th className="num">Version</th><th>Created</th></tr></thead><tbody>{hypotheses.map(h => <tr key={h.id}><td><strong>{h.title}</strong><div className="ds-cell-note">{h.thesis.slice(0, 120)}{h.thesis.length > 120 ? '…' : ''}</div></td><td>{h.symbol}</td><td><Pill status={h.status} /></td><td className="num">v{h.version}</td><td>{new Date(h.created_at).toLocaleDateString()}</td></tr>)}</tbody></table></div>
        : <EmptyState>No hypotheses yet. Write a testable thesis in Experiment Lab; it will be tracked here through review.</EmptyState>}
    </Panel>}

    {tab === 'Saved' && <Panel title="Saved research reports" action={<span className="tag"><BookMarked size={12} /> {reports.length} reports</span>}>
      {reports.length
        ? <div className="table-scroll"><table className="ds-table"><thead><tr><th>Question</th><th>Review status</th><th>Evidence</th><th>Created</th></tr></thead><tbody>{reports.map(r => <tr key={r.id}><td>{r.query}</td><td><Pill status={r.status} /></td><td><Pill status={r.evidence_verified ? 'VERIFIED' : 'PENDING'}>{r.evidence_verified ? 'Verified' : 'Unverified'}</Pill></td><td>{new Date(r.created_at).toLocaleDateString()}</td></tr>)}</tbody></table></div>
        : <EmptyState>Reports you generate in Research Intelligence are saved here for review and citation.</EmptyState>}
    </Panel>}

    <section className="panel"><h3>Research lifecycle</h3><div className="timeline"><span>Source ingestion</span><i /> <span>Evidence review</span><i /> <span>Hypothesis</span><i /> <span>Experiment</span><i /> <span>Risk approval</span></div></section>
  </>;
}

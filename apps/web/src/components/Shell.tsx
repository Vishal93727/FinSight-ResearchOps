import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Bell, ChevronDown, LogOut, Search, ShieldCheck } from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { apiRequest } from '../lib/api';
import type { SessionUser } from '../lib/auth';
import { BrandMark } from './Brand';

export type NavItem = { id: string; label: string; icon: LucideIcon; keywords?: string };
type Job = { id: string; task_name: string; status: string; error_message: string | null; created_at: string };

function useDismiss(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => { if (ref.current && !ref.current.contains(event.target as Node)) close(); };
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') close(); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey); };
  }, [open, close]);
  return ref;
}

const pretty = (value: string) => value.replace(/[._]/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
function ago(iso: string): string {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

function PageSearch({ items, onGo }: { items: NavItem[]; onGo: (id: string) => void }) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const close = useCallback(() => setOpen(false), []);
  const ref = useDismiss(open, close);
  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? items.filter(item => `${item.label} ${item.keywords ?? ''}`.toLowerCase().includes(q)) : items;
  }, [items, query]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); input.current?.focus(); setOpen(true); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  const go = (id: string) => { onGo(id); setQuery(''); setOpen(false); input.current?.blur(); };
  return (
    <div className="shell-search" ref={ref}>
      <Search size={16} aria-hidden="true" />
      <input ref={input} value={query} placeholder="Search pages…" aria-label="Search pages" onFocus={() => setOpen(true)} onChange={e => { setQuery(e.target.value); setOpen(true); }}
        onKeyDown={e => { if (e.key === 'Enter' && matches[0]) go(matches[0].id); }} />
      <kbd>Ctrl K</kbd>
      {open && (
        <ul className="shell-pop shell-search-pop" role="listbox">
          {matches.length === 0 && <li className="shell-pop-empty">No page matches “{query}”.</li>}
          {matches.map(item => { const Icon = item.icon; return <li key={item.id}><button type="button" onClick={() => go(item.id)}><Icon size={15} />{item.label}</button></li>; })}
        </ul>
      )}
    </div>
  );
}

function Notifications({ token }: { token: string }) {
  const [open, setOpen] = useState(false);
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [error, setError] = useState('');
  const close = useCallback(() => setOpen(false), []);
  const ref = useDismiss(open, close);
  const load = useCallback(() => {
    apiRequest<Job[]>('/jobs?limit=8', { token }).then(rows => { setJobs(rows); setError(''); }).catch(err => setError(err instanceof Error ? err.message : 'Unable to load notifications'));
  }, [token]);
  useEffect(() => { load(); }, [load]);
  const attention = (jobs ?? []).filter(job => ['FAILED', 'QUEUE_FAILED'].includes(job.status.toUpperCase())).length;
  return (
    <div className="shell-bell" ref={ref}>
      <button type="button" className="shell-icon-button" aria-label={`Notifications${attention ? `, ${attention} need attention` : ''}`} aria-expanded={open} onClick={() => { setOpen(v => !v); if (!open) load(); }}>
        <Bell size={18} />{attention > 0 && <span className="shell-badge">{attention}</span>}
      </button>
      {open && (
        <div className="shell-pop shell-bell-pop" role="dialog" aria-label="Recent background jobs">
          <strong>Recent background jobs</strong>
          {error && <p className="shell-pop-empty">{error}</p>}
          {!error && jobs === null && <p className="shell-pop-empty">Loading…</p>}
          {!error && jobs?.length === 0 && <p className="shell-pop-empty">No background jobs yet.</p>}
          <ul>{jobs?.map(job => (
            <li key={job.id}><span className={`ds-pill ${/FAIL/.test(job.status) ? 'bad' : job.status === 'SUCCEEDED' ? 'good' : 'warn'}`}>{pretty(job.status.toLowerCase())}</span>
              <div><b>{pretty(job.task_name)}</b><small>{job.error_message ?? ago(job.created_at)}</small></div></li>
          ))}</ul>
        </div>
      )}
    </div>
  );
}

function UserMenu({ user, onSignOut }: { user: SessionUser; onSignOut: () => void }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const ref = useDismiss(open, close);
  const first = user.full_name.split(' ')[0] || user.full_name;
  return (
    <div className="shell-user" ref={ref}>
      <button type="button" className="shell-user-button" aria-expanded={open} aria-haspopup="menu" onClick={() => setOpen(v => !v)}>
        <span className="avatar">{user.full_name.slice(0, 1).toUpperCase()}</span><span className="shell-user-name">{first}</span><ChevronDown size={15} />
      </button>
      {open && (
        <div className="shell-pop shell-user-pop" role="menu">
          <div className="shell-user-id"><strong>{user.full_name}</strong><small>{user.email}</small>
            <div className="role-list">{user.roles.map(role => <span className="tag" key={role.key}>{role.key.replaceAll('_', ' ')}</span>)}</div></div>
          <button type="button" role="menuitem" onClick={onSignOut}><LogOut size={15} /> Sign out</button>
        </div>
      )}
    </div>
  );
}

export function Shell({ token, user, items, active, onNavigate, onSignOut, children }: {
  token: string; user: SessionUser; items: NavItem[]; active: string; onNavigate: (id: string) => void; onSignOut: () => void; children: ReactNode;
}) {
  const current = items.find(item => item.id === active);
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand"><BrandMark size={34} /><div><strong>FinSight</strong><small>ResearchOps</small></div></div>
        <nav aria-label="Primary">{items.map(item => { const Icon = item.icon; return (
          <button key={item.id} className={`nav-item ${active === item.id ? 'active' : ''}`} aria-current={active === item.id ? 'page' : undefined} title={item.label} onClick={() => onNavigate(item.id)}><Icon size={17} /><span>{item.label}</span></button>
        ); })}</nav>
        <div className="sidebar-bottom"><div className="sidebar-safety"><ShieldCheck size={15} /><span>Research &amp; paper simulation only. No live trading.</span></div></div>
      </aside>
      <main className="main-content">
        <header className="topbar">
          <PageSearch items={items} onGo={onNavigate} />
          <div className="topbar-right"><Notifications token={token} /><UserMenu user={user} onSignOut={onSignOut} /></div>
        </header>
        <div className="page-content" aria-label={current?.label}>{children}</div>
        <footer>FinSight ResearchOps <span>Research and paper simulation only · No live trading</span></footer>
      </main>
    </div>
  );
}

import type { ReactNode } from 'react';

export function PageHeader({ title, subtitle, action }: { title: string; subtitle?: string; action?: ReactNode }) {
  return (
    <div className="ds-page-header">
      <div><h1>{title}</h1>{subtitle && <p>{subtitle}</p>}</div>
      {action && <div>{action}</div>}
    </div>
  );
}

export function Kpi({ label, value, sub, tone, icon, spark }: { label: string; value: ReactNode; sub?: ReactNode; tone?: 'up' | 'down' | 'neutral'; icon?: ReactNode; spark?: ReactNode }) {
  return (
    <div className="ds-kpi">
      <span className="ds-kpi-label">{icon && <i className="ds-kpi-icon" aria-hidden="true">{icon}</i>}{label}</span>
      <div className="ds-kpi-main"><strong>{value}</strong>{spark}</div>
      {sub !== undefined && <small className={tone ?? 'neutral'}>{sub}</small>}
    </div>
  );
}

export function Panel({ title, action, children, className = '' }: { title?: string; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`ds-panel ${className}`}>
      {(title || action) && <header><h2>{title}</h2>{action}</header>}
      {children}
    </section>
  );
}

export function Tabs<T extends string>({ tabs, active, onChange }: { tabs: readonly T[]; active: T; onChange: (tab: T) => void }) {
  return (
    <div className="ds-tabs" role="tablist">
      {tabs.map(tab => (
        <button key={tab} role="tab" aria-selected={tab === active} className={tab === active ? 'active' : ''} onClick={() => onChange(tab)}>{tab}</button>
      ))}
    </div>
  );
}

export type Tone = 'good' | 'warn' | 'bad' | 'info' | 'muted';

export function statusTone(status: string | null | undefined): Tone {
  const value = (status ?? '').toUpperCase();
  if (['SUCCEEDED', 'APPROVED', 'APPROVED_FOR_PAPER', 'PASS', 'STABLE', 'FILLED', 'OK', 'READY', 'ACTIVE', 'VERIFIED', 'HEALTHY', 'ONLINE'].includes(value)) return 'good';
  if (['PENDING', 'UNDER_REVIEW', 'REVIEW', 'RUNNING', 'QUEUED', 'AWAITING_REVIEW', 'HUMAN_APPROVAL_PENDING', 'PARTIALLY_FILLED', 'VALIDATION_PENDING'].includes(value)) return 'warn';
  if (['FAILED', 'REJECTED', 'REJECT', 'DRIFT', 'CANCELLED', 'SUSPENDED', 'ERROR', 'UNHEALTHY', 'MISMATCH'].includes(value)) return 'bad';
  return 'muted';
}

export function Pill({ status, children }: { status?: string | null; children?: ReactNode }) {
  return <span className={`ds-pill ${statusTone(status)}`}>{children ?? status ?? '—'}</span>;
}

export function EmptyState({ children }: { children: ReactNode }) {
  return <div className="ds-empty" role="note">{children}</div>;
}

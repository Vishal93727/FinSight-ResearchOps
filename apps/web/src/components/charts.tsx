import { useMemo, useState } from 'react';

export type Series = { name: string; color: string; values: Array<number | null> };

const PAD = { top: 12, right: 14, bottom: 26, left: 52 };

function niceTicks(min: number, max: number, count = 5): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0, 1];
  if (min === max) { min -= 1; max += 1; }
  const raw = (max - min) / (count - 1);
  const pow = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * pow).find(s => s >= raw) ?? raw;
  const start = Math.floor(min / step) * step;
  const ticks: number[] = [];
  // Always end on the first tick at or above the data maximum, otherwise the top of the line is clipped.
  for (let v = start; ticks.length < 50; v += step) { ticks.push(Number(v.toFixed(10))); if (v >= max - step * 1e-9) break; }
  return ticks;
}

export function LineChart({ labels, series, height = 260, format = v => v.toFixed(2), ariaLabel, baseline }: {
  labels: string[]; series: Series[]; height?: number; format?: (value: number) => string;
  ariaLabel: string; baseline?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const width = 720;
  const geometry = useMemo(() => {
    const all = series.flatMap(item => item.values).filter((v): v is number => v !== null && Number.isFinite(v));
    if (!all.length || labels.length < 2) return null;
    const ticks = niceTicks(Math.min(...all, baseline ?? Infinity), Math.max(...all, baseline ?? -Infinity));
    const lo = ticks[0], hi = ticks[ticks.length - 1];
    const x = (i: number) => PAD.left + (i / (labels.length - 1)) * (width - PAD.left - PAD.right);
    const y = (v: number) => PAD.top + (1 - (v - lo) / (hi - lo || 1)) * (height - PAD.top - PAD.bottom);
    const paths = series.map(item => {
      let d = '';
      let pen = false;
      item.values.forEach((v, i) => {
        if (v === null || !Number.isFinite(v)) { pen = false; return; }
        d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
        pen = true;
      });
      return d;
    });
    const step = Math.max(1, Math.ceil(labels.length / 6));
    const last = labels.length - 1;
    const xTicks = labels.map((label, i) => ({ label, i })).filter(({ i }) => i === last || (i % step === 0 && last - i >= Math.ceil(step / 2)));
    return { ticks, x, y, paths, xTicks };
  }, [labels, series, height, baseline]);

  if (!geometry) return <div className="ds-empty" role="note">Not enough data to draw this chart yet.</div>;
  const { ticks, x, y, paths, xTicks } = geometry;

  function onMove(event: React.MouseEvent<SVGRectElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const ratio = (event.clientX - box.left) / box.width;
    setHover(Math.max(0, Math.min(labels.length - 1, Math.round(ratio * (labels.length - 1)))));
  }

  return (
    <figure className="ds-chart">
      <figcaption className="ds-legend">
        {series.map(item => <span key={item.name}><i style={{ background: item.color }} />{item.name}</span>)}
      </figcaption>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={ariaLabel} preserveAspectRatio="none">
        {ticks.map(t => (
          <g key={t}>
            <line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} className="ds-grid" />
            <text x={PAD.left - 8} y={y(t) + 3} textAnchor="end" className="ds-axis">{format(t)}</text>
          </g>
        ))}
        {baseline !== undefined && <line x1={PAD.left} x2={width - PAD.right} y1={y(baseline)} y2={y(baseline)} className="ds-baseline" />}
        {xTicks.map(({ label, i }) => (
          <text key={`${label}-${i}`} x={x(i)} y={height - 8} textAnchor={i === 0 ? 'start' : i === labels.length - 1 ? 'end' : 'middle'} className="ds-axis">{label}</text>
        ))}
        {paths.map((d, i) => <path key={series[i].name} d={d} fill="none" stroke={series[i].color} strokeWidth={1.8} strokeLinejoin="round" />)}
        {hover !== null && (
          <g pointerEvents="none">
            <line x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={height - PAD.bottom} className="ds-cursor" />
            {series.map(item => item.values[hover] != null && <circle key={item.name} cx={x(hover)} cy={y(item.values[hover] as number)} r={3.5} fill={item.color} />)}
          </g>
        )}
        <rect x={PAD.left} y={PAD.top} width={width - PAD.left - PAD.right} height={height - PAD.top - PAD.bottom}
          fill="transparent" onMouseMove={onMove} onMouseLeave={() => setHover(null)} />
      </svg>
      {hover !== null && (
        <div className="ds-tooltip" role="status">
          <strong>{labels[hover]}</strong>
          {series.map(item => <span key={item.name}><i style={{ background: item.color }} />{item.name}: {item.values[hover] == null ? '—' : format(item.values[hover] as number)}</span>)}
        </div>
      )}
    </figure>
  );
}

export function BarChart({ labels, values, height = 200, width = 720, format = v => v.toFixed(2), ariaLabel }: {
  labels: string[]; values: number[]; height?: number; width?: number; format?: (value: number) => string; ariaLabel: string;
}) {
  if (!values.length) return <div className="ds-empty" role="note">No data to chart yet.</div>;
  const ticks = niceTicks(Math.min(0, ...values), Math.max(0, ...values), 4);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const y = (v: number) => PAD.top + (1 - (v - lo) / (hi - lo || 1)) * (height - PAD.top - PAD.bottom);
  const slot = (width - PAD.left - PAD.right) / values.length;
  return (
    <figure className="ds-chart">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={ariaLabel} preserveAspectRatio="none">
        {ticks.map(t => (
          <g key={t}>
            <line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} className="ds-grid" />
            <text x={PAD.left - 8} y={y(t) + 3} textAnchor="end" className="ds-axis">{format(t)}</text>
          </g>
        ))}
        {values.map((v, i) => (
          <g key={`${labels[i]}-${i}`}>
            <rect x={PAD.left + i * slot + slot * 0.2} width={slot * 0.6} y={Math.min(y(v), y(0))}
              height={Math.max(1, Math.abs(y(v) - y(0)))} fill={v >= 0 ? 'var(--green)' : 'var(--red)'} rx={2}>
              <title>{`${labels[i]}: ${format(v)}`}</title>
            </rect>
            {(values.length <= 12 || i % Math.ceil(values.length / 8) === 0) &&
              <text x={PAD.left + i * slot + slot / 2} y={height - 8} textAnchor="middle" className="ds-axis">{labels[i]}</text>}
          </g>
        ))}
      </svg>
    </figure>
  );
}

export function Meter({ label, value, limit, format = v => v.toFixed(2) }: {
  label: string; value: number; limit: number; format?: (value: number) => string;
}) {
  const ratio = limit > 0 ? value / limit : 0;
  const tone = ratio > 1 ? 'bad' : ratio >= 0.7 ? 'warn' : 'ok';
  return (
    <div className="ds-meter">
      <div><span>{label}</span><strong>{format(value)} / {format(limit)}</strong></div>
      <div className={`ds-meter-bar ${tone}`} role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={value}>
        <i style={{ width: `${Math.min(100, Math.max(0, ratio * 100))}%` }} />
      </div>
    </div>
  );
}

export function Donut({ value, label, caption }: { value: number; label: string; caption?: string }) {
  const clamped = Math.max(0, Math.min(1, value));
  const radius = 42, circumference = 2 * Math.PI * radius;
  return (
    <div className="ds-donut" role="img" aria-label={`${label}: ${(clamped * 100).toFixed(0)} percent`}>
      <svg viewBox="0 0 100 100">
        <circle cx="50" cy="50" r={radius} className="ds-donut-track" />
        <circle cx="50" cy="50" r={radius} className="ds-donut-value" strokeDasharray={`${clamped * circumference} ${circumference}`} transform="rotate(-90 50 50)" />
        <text x="50" y="54" textAnchor="middle">{(clamped * 100).toFixed(0)}%</text>
      </svg>
      <span>{caption ?? label}</span>
    </div>
  );
}

/** Tiny trend line for KPI tiles. Needs at least two points; renders nothing otherwise. */
export function Sparkline({ values, color = '#4cc9f0', width = 96, height = 28 }: { values: number[]; color?: string; width?: number; height?: number }) {
  const clean = values.filter(Number.isFinite);
  if (clean.length < 2) return null;
  const lo = Math.min(...clean), hi = Math.max(...clean), span = hi - lo || 1;
  const d = clean.map((v, i) => `${i ? 'L' : 'M'}${((i / (clean.length - 1)) * (width - 2) + 1).toFixed(1)},${(height - 2 - ((v - lo) / span) * (height - 4)).toFixed(1)}`).join('');
  return <svg className="ds-spark" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true"><path d={d} fill="none" stroke={color} strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" /></svg>;
}

/** Two bars per label (e.g. strategy vs benchmark per period). */
export function PairedBarChart({ labels, a, b, nameA, nameB, height = 220, format = v => v.toFixed(1), ariaLabel }: {
  labels: string[]; a: number[]; b: Array<number | null>; nameA: string; nameB: string; height?: number; format?: (value: number) => string; ariaLabel: string;
}) {
  const width = 720;
  if (!a.length) return <div className="ds-empty" role="note">No data to chart yet.</div>;
  const flat = [...a, ...b.filter((v): v is number => v !== null)];
  const ticks = niceTicks(Math.min(0, ...flat), Math.max(0, ...flat), 5);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const y = (v: number) => PAD.top + (1 - (v - lo) / (hi - lo || 1)) * (height - PAD.top - PAD.bottom);
  const slot = (width - PAD.left - PAD.right) / a.length;
  const every = Math.ceil(a.length / 8);
  return (
    <figure className="ds-chart">
      <figcaption className="ds-legend"><span><i style={{ background: '#4cc9f0' }} />{nameA}</span><span><i style={{ background: '#f6c177' }} />{nameB}</span></figcaption>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={ariaLabel} preserveAspectRatio="none">
        {ticks.map(t => <g key={t}><line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} className="ds-grid" /><text x={PAD.left - 8} y={y(t) + 3} textAnchor="end" className="ds-axis">{format(t)}</text></g>)}
        {a.map((v, i) => {
          const w = slot * 0.36, x0 = PAD.left + i * slot + slot * 0.1;
          const bv = b[i];
          return <g key={`${labels[i]}-${i}`}>
            <rect x={x0} width={w} y={Math.min(y(v), y(0))} height={Math.max(1, Math.abs(y(v) - y(0)))} fill="#4cc9f0" rx={1.5}><title>{`${labels[i]} ${nameA}: ${format(v)}`}</title></rect>
            {bv !== null && bv !== undefined && <rect x={x0 + w + 1} width={w} y={Math.min(y(bv), y(0))} height={Math.max(1, Math.abs(y(bv) - y(0)))} fill="#f6c177" rx={1.5}><title>{`${labels[i]} ${nameB}: ${format(bv)}`}</title></rect>}
            {i % every === 0 && <text x={PAD.left + i * slot + slot / 2} y={height - 8} textAnchor="middle" className="ds-axis">{labels[i]}</text>}
          </g>;
        })}
      </svg>
    </figure>
  );
}

/** Histogram of values with a marked mean. */
export function Histogram({ values, bins = 24, height = 220, format = v => v.toFixed(2), ariaLabel }: { values: number[]; bins?: number; height?: number; format?: (value: number) => string; ariaLabel: string }) {
  const width = 720;
  const clean = values.filter(Number.isFinite);
  if (clean.length < 5) return <div className="ds-empty" role="note">Not enough observations for a distribution yet.</div>;
  const lo = Math.min(...clean), hi = Math.max(...clean), span = hi - lo || 1;
  const counts = Array.from({ length: bins }, () => 0);
  clean.forEach(v => { counts[Math.min(bins - 1, Math.floor(((v - lo) / span) * bins))] += 1; });
  const maxCount = Math.max(...counts);
  const ticks = niceTicks(0, maxCount, 4);
  const top = ticks[ticks.length - 1];
  const y = (v: number) => PAD.top + (1 - v / (top || 1)) * (height - PAD.top - PAD.bottom);
  const slot = (width - PAD.left - PAD.right) / bins;
  const mean = clean.reduce((s, v) => s + v, 0) / clean.length;
  const xMean = PAD.left + ((mean - lo) / span) * (width - PAD.left - PAD.right);
  return (
    <figure className="ds-chart">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={ariaLabel} preserveAspectRatio="none">
        {ticks.map(t => <g key={t}><line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} className="ds-grid" /><text x={PAD.left - 8} y={y(t) + 3} textAnchor="end" className="ds-axis">{t}</text></g>)}
        {counts.map((c, i) => {
          const from = lo + (i / bins) * span;
          const mid = from + span / bins / 2;
          return <rect key={i} x={PAD.left + i * slot + 1} width={Math.max(1, slot - 2)} y={y(c)} height={Math.max(0, y(0) - y(c))} fill={mid >= 0 ? 'rgba(63,214,160,.8)' : 'rgba(255,123,138,.8)'} rx={1.5}><title>{`${format(from)} to ${format(from + span / bins)}: ${c}`}</title></rect>;
        })}
        <line x1={xMean} x2={xMean} y1={PAD.top} y2={height - PAD.bottom} className="ds-baseline" />
        <text x={PAD.left} y={height - 8} className="ds-axis">{format(lo)}</text>
        <text x={xMean} y={height - 8} textAnchor="middle" className="ds-axis">mean {format(mean)}</text>
        <text x={width - PAD.right} y={height - 8} textAnchor="end" className="ds-axis">{format(hi)}</text>
      </svg>
    </figure>
  );
}

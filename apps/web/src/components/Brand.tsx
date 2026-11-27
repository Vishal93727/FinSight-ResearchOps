import { useId } from 'react';

/** FinSight mark: rising bars with a trend arrow. */
export function BrandMark({ size = 40 }: { size?: number }) {
  const id = useId().replace(/:/g, '');
  return (
    <svg className="brand-svg" width={size} height={size} viewBox="0 0 64 64" role="img" aria-label="FinSight logo">
      <defs>
        <linearGradient id={`bm${id}`} x1="0" y1="1" x2="0.4" y2="0">
          <stop offset="0" stopColor="#1f63ff" />
          <stop offset="1" stopColor="#52d8ff" />
        </linearGradient>
      </defs>
      <rect x="8" y="40" width="12" height="18" rx="2.5" fill={`url(#bm${id})`} />
      <rect x="26" y="29" width="12" height="29" rx="2.5" fill={`url(#bm${id})`} />
      <rect x="44" y="17" width="12" height="41" rx="2.5" fill={`url(#bm${id})`} />
      <path d="M6 31 L22 19 L33 25 L53 7" fill="none" stroke={`url(#bm${id})`} strokeWidth="4.2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M42 6 H54 V18" fill="none" stroke={`url(#bm${id})`} strokeWidth="4.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

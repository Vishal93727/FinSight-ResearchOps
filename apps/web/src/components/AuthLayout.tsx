import type { ReactNode } from 'react';
import bullHero from '../assets/bull-hero.jpg';
import { BrandMark } from './Brand';

/** Split-screen layout shared by Sign in and Create account: brand + bull hero on the left, form card on the right. */
export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <main className="auth-page">
      <section className="auth-hero" aria-label="About FinSight ResearchOps">
        <div className="auth-hero-copy">
          <BrandMark size={68} />
          <h1>FinSight<br />ResearchOps</h1>
          <p className="auth-tagline">Research. Analyze. Backtest. Innovate.</p>
          <p className="auth-sub">AI-Powered Financial Research &amp; Quantitative Strategy Platform</p>
        </div>
        <img className="auth-bull" src={bullHero} alt="" aria-hidden="true" draggable={false} />
      </section>
      <section className="auth-panel">
        <div className="auth-card">{children}</div>
        <p className="auth-footnote">Secure · Reliable · Research Driven</p>
      </section>
    </main>
  );
}

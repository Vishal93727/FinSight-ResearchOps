import { useMemo, useState, type FormEvent } from 'react';
import { Eye, EyeOff, Lock, Mail, User } from 'lucide-react';
import { AuthLayout } from '../components/AuthLayout';
import { GoogleSignInButton } from '../components/GoogleSignInButton';
import { registerAccount, signInWithGoogle, signInWithPassword, useAuthConfig, type AuthResult } from '../lib/auth';

const MIN_PASSWORD = 10;

function strength(password: string): { score: number; label: string } {
  if (!password) return { score: 0, label: '' };
  let score = 0;
  if (password.length >= MIN_PASSWORD) score += 1;
  if (password.length >= 14) score += 1;
  if (/[a-z]/.test(password) && /[A-Z]/.test(password)) score += 1;
  if (/\d/.test(password) && /[^A-Za-z0-9]/.test(password)) score += 1;
  return { score, label: ['Too short', 'Weak', 'Fair', 'Good', 'Strong'][password.length < MIN_PASSWORD ? 0 : score] };
}

export function RegisterPage({ onLogin, onShowLogin }: { onLogin: (token: string, user: AuthResult['user']) => void; onShowLogin: () => void }) {
  const { config, loaded } = useAuthConfig();
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const meter = useMemo(() => strength(password), [password]);
  const mismatch = confirm.length > 0 && confirm !== password;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError('');
    if (password.length < MIN_PASSWORD) { setError(`Use at least ${MIN_PASSWORD} characters for your password.`); return; }
    if (password !== confirm) { setError('The two passwords do not match.'); return; }
    if (!accepted) { setError('Please confirm the research-only notice to continue.'); return; }
    setBusy(true);
    try {
      await registerAccount(fullName.trim(), email.trim(), password);
      const result = await signInWithPassword(email.trim(), password);
      onLogin(result.access_token, result.user);
    } catch (err) { setError(err instanceof Error ? err.message : 'Unable to create the account'); setBusy(false); }
  }

  async function google(credential: string) {
    setBusy(true); setError('');
    try { const result = await signInWithGoogle(credential); onLogin(result.access_token, result.user); }
    catch (err) { setError(err instanceof Error ? err.message : 'Google sign-up failed'); setBusy(false); }
  }

  const closed = loaded && !config.allow_self_registration;
  return (
    <AuthLayout>
      <form onSubmit={submit} className="auth-form">
        <h2>Create your account</h2>
        <p className="auth-lead">Start researching, backtesting and paper-trading in minutes</p>
        {closed && <p className="error-banner" role="alert">Self-registration is turned off on this platform. Please contact your administrator for an account.</p>}
        <label className="auth-field">
          <span className="sr-only">Full name</span>
          <User size={18} aria-hidden="true" />
          <input required minLength={2} maxLength={160} autoComplete="name" value={fullName} onChange={e => setFullName(e.target.value)} placeholder="Full name" disabled={closed} />
        </label>
        <label className="auth-field">
          <span className="sr-only">Email address</span>
          <Mail size={18} aria-hidden="true" />
          <input type="email" required autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} placeholder="Email address" disabled={closed} />
        </label>
        <label className="auth-field">
          <span className="sr-only">Password</span>
          <Lock size={18} aria-hidden="true" />
          <input type={showPassword ? 'text' : 'password'} required minLength={MIN_PASSWORD} maxLength={128} autoComplete="new-password" value={password} onChange={e => setPassword(e.target.value)} placeholder={`Password (min. ${MIN_PASSWORD} characters)`} disabled={closed} />
          <button type="button" className="auth-eye" onClick={() => setShowPassword(v => !v)} aria-label={showPassword ? 'Hide password' : 'Show password'}>
            {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
          </button>
        </label>
        {password && (
          <div className="auth-strength" aria-live="polite">
            <div className="auth-strength-bars" data-score={password.length < MIN_PASSWORD ? 0 : meter.score}>{[1, 2, 3, 4].map(n => <i key={n} />)}</div>
            <span>{meter.label}</span>
          </div>
        )}
        <label className={`auth-field${mismatch ? ' has-error' : ''}`}>
          <span className="sr-only">Confirm password</span>
          <Lock size={18} aria-hidden="true" />
          <input type={showPassword ? 'text' : 'password'} required autoComplete="new-password" value={confirm} onChange={e => setConfirm(e.target.value)} placeholder="Confirm password" disabled={closed} aria-invalid={mismatch} />
        </label>
        {mismatch && <p className="auth-hint is-error">Passwords do not match.</p>}
        <label className="auth-check auth-terms">
          <input type="checkbox" checked={accepted} onChange={e => setAccepted(e.target.checked)} disabled={closed} />
          <span>I understand FinSight is for research and paper simulation only and does not provide investment advice or place live trades.</span>
        </label>
        {error && <p className="error-banner" role="alert">{error}</p>}
        <button className="auth-primary" disabled={busy || closed}>{busy ? 'Creating account…' : 'Create account'}</button>
        <div className="auth-divider"><span>Or sign up with</span></div>
        <GoogleSignInButton clientId={closed ? null : config.google_client_id} text="signup_with" disabled={busy} onCredential={google} onError={setError} />
        <p className="auth-switch">Already have an account? <button type="button" className="auth-link" onClick={onShowLogin}>Sign in</button></p>
      </form>
    </AuthLayout>
  );
}

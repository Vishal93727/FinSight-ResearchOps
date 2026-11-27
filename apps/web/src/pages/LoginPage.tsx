import { useState, type FormEvent } from 'react';
import { Eye, EyeOff, Lock, Mail } from 'lucide-react';
import { AuthLayout } from '../components/AuthLayout';
import { GoogleSignInButton } from '../components/GoogleSignInButton';
import { signInWithGoogle, signInWithPassword, useAuthConfig, type AuthResult } from '../lib/auth';

const REMEMBER_KEY = 'finsight.remembered-email';
function readRemembered(): string {
  try { return window.localStorage.getItem(REMEMBER_KEY) ?? ''; } catch { return ''; }
}
function writeRemembered(email: string | null) {
  try { if (email) window.localStorage.setItem(REMEMBER_KEY, email); else window.localStorage.removeItem(REMEMBER_KEY); } catch { /* storage unavailable: nothing to remember */ }
}

export function LoginPage({ onLogin, onShowRegister }: { onLogin: (token: string, user: AuthResult['user']) => void; onShowRegister: () => void }) {
  const { config } = useAuthConfig();
  const remembered = readRemembered();
  const [email, setEmail] = useState(remembered);
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(Boolean(remembered));
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [resetNote, setResetNote] = useState(false);

  function finish(result: AuthResult, rememberEmail: boolean) {
    writeRemembered(rememberEmail ? result.user.email : null);
    onLogin(result.access_token, result.user);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true); setError('');
    try { finish(await signInWithPassword(email.trim(), password), remember); }
    catch (err) { setError(err instanceof Error ? err.message : 'Unable to sign in'); setBusy(false); }
  }

  async function google(credential: string) {
    setBusy(true); setError('');
    try { finish(await signInWithGoogle(credential), remember); }
    catch (err) { setError(err instanceof Error ? err.message : 'Google sign-in failed'); setBusy(false); }
  }

  return (
    <AuthLayout>
      <form onSubmit={submit} className="auth-form">
        <h2>Welcome Back</h2>
        <p className="auth-lead">Sign in to your account</p>
        <label className="auth-field">
          <span className="sr-only">Email address</span>
          <Mail size={18} aria-hidden="true" />
          <input type="email" required autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} placeholder="Email address" />
        </label>
        <label className="auth-field">
          <span className="sr-only">Password</span>
          <Lock size={18} aria-hidden="true" />
          <input type={showPassword ? 'text' : 'password'} required autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} placeholder="Password" />
          <button type="button" className="auth-eye" onClick={() => setShowPassword(v => !v)} aria-label={showPassword ? 'Hide password' : 'Show password'}>
            {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
          </button>
        </label>
        <div className="auth-row">
          <label className="auth-check"><input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} /> Remember me</label>
          <button type="button" className="auth-link" onClick={() => setResetNote(v => !v)}>Forgot password?</button>
        </div>
        {resetNote && <p className="auth-hint" role="note">Self-service password reset is not available yet. Ask a platform administrator to reset your account, or sign in with Google if you registered that way.</p>}
        {error && <p className="error-banner" role="alert">{error}</p>}
        <button className="auth-primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        <div className="auth-divider"><span>Or continue with</span></div>
        <GoogleSignInButton clientId={config.google_client_id} text="continue_with" disabled={busy} onCredential={google} onError={setError} />
        <p className="auth-switch">
          Don&apos;t have an account?{' '}
          {config.allow_self_registration
            ? <button type="button" className="auth-link" onClick={onShowRegister}>Create account</button>
            : <span>Contact your administrator</span>}
        </p>
      </form>
    </AuthLayout>
  );
}

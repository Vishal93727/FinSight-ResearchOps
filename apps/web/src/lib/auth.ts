import { useEffect, useState } from 'react';
import { apiRequest } from './api';

export type SessionUser = { id: string; full_name: string; email: string; roles: { key: string }[] };
export type AuthResult = { access_token: string; user: SessionUser };
export type AuthConfig = { allow_self_registration: boolean; google_client_id: string | null };

const FALLBACK: AuthConfig = { allow_self_registration: true, google_client_id: null };

/** Public sign-in options (is Google configured, is self-registration open). */
export function useAuthConfig(): { config: AuthConfig; loaded: boolean } {
  const [config, setConfig] = useState<AuthConfig>(FALLBACK);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    let live = true;
    apiRequest<AuthConfig>('/auth/config')
      .then(value => { if (live) setConfig(value); })
      .catch(() => { /* API unreachable: keep the safe defaults; sign-in will show its own error */ })
      .finally(() => { if (live) setLoaded(true); });
    return () => { live = false; };
  }, []);
  return { config, loaded };
}

export function signInWithPassword(email: string, password: string): Promise<AuthResult> {
  return apiRequest<AuthResult>('/auth/login', { method: 'POST', body: new URLSearchParams({ username: email, password }) });
}

export function signInWithGoogle(credential: string): Promise<AuthResult> {
  return apiRequest<AuthResult>('/auth/google', { method: 'POST', body: JSON.stringify({ credential }) });
}

export function registerAccount(fullName: string, email: string, password: string) {
  return apiRequest<SessionUser>('/auth/register', { method: 'POST', body: JSON.stringify({ full_name: fullName, email, password }) });
}

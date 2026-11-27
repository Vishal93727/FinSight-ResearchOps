import { useEffect, useRef, useState } from 'react';

type GoogleIdentityApi = {
  initialize(config: { client_id: string; callback: (response: { credential?: string }) => void; cancel_on_tap_outside?: boolean }): void;
  renderButton(parent: HTMLElement, options: Record<string, unknown>): void;
};
declare global {
  interface Window { google?: { accounts: { id: GoogleIdentityApi } } }
}

let gsiLoader: Promise<void> | null = null;
function loadGoogleIdentityServices(): Promise<void> {
  if (window.google?.accounts?.id) return Promise.resolve();
  if (!gsiLoader) {
    gsiLoader = new Promise<void>((resolve, reject) => {
      const script = document.createElement('script');
      script.src = 'https://accounts.google.com/gsi/client';
      script.async = true;
      script.defer = true;
      script.onload = () => resolve();
      script.onerror = () => { gsiLoader = null; script.remove(); reject(new Error('Could not load Google sign-in.')); };
      document.head.appendChild(script);
    });
  }
  return gsiLoader;
}

function GoogleG() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.5 0 6.6 1.2 9.1 3.6l6.8-6.8C35.8 2.4 30.3 0 24 0 14.6 0 6.5 5.4 2.6 13.2l7.9 6.1C12.4 13.5 17.7 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.7c-.6 3-2.3 5.5-4.8 7.2l7.6 5.9c4.4-4.1 7-10.1 7-17.6z" />
      <path fill="#FBBC05" d="M10.5 28.7c-.5-1.5-.8-3-.8-4.7s.3-3.2.8-4.7l-7.9-6.1C.9 16.4 0 20.1 0 24s.9 7.6 2.6 10.8l7.9-6.1z" />
      <path fill="#34A853" d="M24 48c6.5 0 11.9-2.1 15.9-5.8l-7.6-5.9c-2.1 1.4-4.8 2.3-8.3 2.3-6.3 0-11.6-4-13.5-9.8l-7.9 6.1C6.5 42.6 14.6 48 24 48z" />
    </svg>
  );
}

type Props = {
  clientId: string | null;
  text?: 'signin_with' | 'signup_with' | 'continue_with';
  disabled?: boolean;
  onCredential: (credential: string) => void;
  onError?: (message: string) => void;
};

/**
 * "Continue with Google" using Google Identity Services. Google renders the real button (required for the ID-token flow);
 * the ID token it returns is verified server-side by POST /auth/google. Without a configured client ID a disabled button is shown.
 */
export function GoogleSignInButton({ clientId, text = 'continue_with', disabled = false, onCredential, onError }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const credentialHandler = useRef(onCredential);
  const errorHandler = useRef(onError);
  credentialHandler.current = onCredential;
  errorHandler.current = onError;
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const node = host.current;
    if (!clientId || !node) return;
    let cancelled = false;
    setFailed(false);
    loadGoogleIdentityServices()
      .then(() => {
        if (cancelled || !window.google) return;
        window.google.accounts.id.initialize({
          client_id: clientId,
          cancel_on_tap_outside: true,
          callback: response => {
            if (response.credential) credentialHandler.current(response.credential);
            else errorHandler.current?.('Google did not return a sign-in credential. Please try again.');
          },
        });
        node.replaceChildren();
        window.google.accounts.id.renderButton(node, {
          type: 'standard', theme: 'filled_black', size: 'large', shape: 'rectangular',
          text, logo_alignment: 'center', width: Math.min(400, Math.max(200, Math.round(node.clientWidth || 360))),
        });
      })
      .catch(() => { if (!cancelled) { setFailed(true); errorHandler.current?.('Google sign-in could not be loaded. Check your network connection or try again.'); } });
    return () => { cancelled = true; };
  }, [clientId, text]);

  if (!clientId) {
    return (
      <button type="button" className="google-fallback" disabled title="Google sign-in is not configured. Set GOOGLE_CLIENT_ID on the API.">
        <GoogleG /> Continue with Google
      </button>
    );
  }
  return (
    <div className={`google-slot${disabled ? ' is-disabled' : ''}`} aria-disabled={disabled}>
      <div ref={host} className="google-host" />
      {failed && <p className="auth-hint">Google sign-in is unavailable right now.</p>}
    </div>
  );
}

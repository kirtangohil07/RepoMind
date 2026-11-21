'use client';
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ApiError, authApi, type AccountInfo, type AuthUser } from '@/lib/api';
import { formatNumber, relativeTime } from '@/lib/format';
import { Link, useRouter } from '@/lib/nav';
import { applyTheme, readThemeChoice, type ThemeChoice } from '@/lib/theme';
import { Dialog, Icon, Spinner } from './ui';

interface AuthCtx { enabled: boolean; user: AuthUser | null; signOut: () => Promise<void> }
const Ctx = createContext<AuthCtx>({ enabled: false, user: null, signOut: async () => undefined });
export const useAuth = () => useContext(Ctx);

// Minimal typing for Google Identity Services (https://accounts.google.com/gsi/client).
interface GoogleId {
  initialize(o: { client_id: string; callback: (r: { credential: string }) => void; auto_select?: boolean; ux_mode?: 'popup' }): void;
  renderButton(el: HTMLElement, o: Record<string, unknown>): void;
  disableAutoSelect(): void;
}
declare global { interface Window { google?: { accounts: { id: GoogleId } } } }

const GSI_SRC = 'https://accounts.google.com/gsi/client';
function loadGsi(): Promise<GoogleId> {
  return new Promise((resolve, reject) => {
    if (window.google?.accounts?.id) return resolve(window.google.accounts.id);
    let s = document.querySelector<HTMLScriptElement>(`script[src="${GSI_SRC}"]`);
    if (!s) { s = document.createElement('script'); s.src = GSI_SRC; s.async = true; s.defer = true; document.head.appendChild(s); }
    s.addEventListener('load', () => (window.google?.accounts?.id ? resolve(window.google.accounts.id) : reject(new Error('gsi'))));
    s.addEventListener('error', () => reject(new Error('gsi')));
  });
}

type State = { phase: 'loading' } | { phase: 'error'; message: string } | { phase: 'ready'; enabled: boolean; clientId: string | null; user: AuthUser | null };

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ phase: 'loading' });
  const router = useRouter();

  const load = useCallback(() => {
    authApi.session()
      .then((s) => setState({ phase: 'ready', enabled: s.enabled, clientId: s.client_id, user: s.user }))
      .catch((e) => setState({ phase: 'error', message: (e as ApiError).message }));
  }, []);
  useEffect(load, [load]);

  // Any API call that comes back 401 means the session expired: show the sign-in screen again.
  useEffect(() => {
    const onUnauthorized = () => setState((s) => (s.phase === 'ready' && s.enabled ? { ...s, user: null } : s));
    window.addEventListener('repomind:unauthorized', onUnauthorized);
    return () => window.removeEventListener('repomind:unauthorized', onUnauthorized);
  }, []);

  const signOut = useCallback(async () => {
    try { await authApi.logout(); } catch { /* the cookie is cleared server-side; ignore network errors */ }
    try { window.google?.accounts.id.disableAutoSelect(); } catch { /* ignore */ }
    setState((s) => (s.phase === 'ready' ? { ...s, user: null } : s));
  }, []);

  // After signing in on the home page, go to the dashboard; on any other page, stay where you were.
  const onSignedIn = useCallback((user: AuthUser) => {
    setState((s) => (s.phase === 'ready' ? { ...s, user } : s));
    if (window.location.pathname === '/') router.replace('/repos');
  }, [router]);

  if (state.phase === 'loading') {
    return <div className="signin" aria-busy="true"><span className="help"><Spinner label="Loading" /> Loading RepoMind…</span></div>;
  }
  if (state.phase === 'error') {
    // Server unreachable: render the app anyway; its own screens show the connection error and a retry.
    return <Ctx.Provider value={{ enabled: false, user: null, signOut }}>{children}</Ctx.Provider>;
  }
  if (state.enabled && !state.user) {
    return <SignIn clientId={state.clientId!} onSignedIn={onSignedIn} />;
  }
  return <Ctx.Provider value={{ enabled: state.enabled, user: state.user, signOut }}>{children}</Ctx.Provider>;
}

function SignIn({ clientId, onSignedIn }: { clientId: string; onSignedIn: (u: AuthUser) => void }) {
  const btnRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [gsiFailed, setGsiFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    loadGsi().then((gid) => {
      if (!alive || !btnRef.current) return;
      gid.initialize({
        client_id: clientId, ux_mode: 'popup',
        callback: async ({ credential }) => {
          setBusy(true); setError(null);
          try { onSignedIn((await authApi.google(credential)).user); }
          catch (e) { setError((e as ApiError).message); setBusy(false); }
        },
      });
      const dark = document.documentElement.dataset.theme !== 'light';
      gid.renderButton(btnRef.current, { theme: dark ? 'filled_black' : 'outline', size: 'large', shape: 'pill', text: 'continue_with', width: 280 });
    }).catch(() => alive && setGsiFailed(true));
    return () => { alive = false; };
  }, [clientId, onSignedIn]);

  return (
    <main id="main" className="signin">
      <div className="card signin-card">
        <div className="brand-mark"><Icon name="logo" size={28} /></div>
        <h1>Sign in to RepoMind</h1>
        <p className="help">Chat with your GitHub repositories, explore their architecture, and review changes.</p>
        <div className="signin-btn">{busy ? <span className="help"><Spinner /> Signing in…</span> : <div ref={btnRef} />}</div>
        {gsiFailed ? <p className="error-text" role="alert">Could not load Google sign-in. Check your connection or ad blocker, then reload.</p> : null}
        {error ? <p className="error-text" role="alert">{error}</p> : null}
        <p className="help" style={{ marginTop: 14, fontSize: 12 }}>We only use your name, email and profile picture to show who is signed in.</p>
      </div>
    </main>
  );
}

function Avatar({ user, size = 28 }: { user: AuthUser; size?: number }) {
  const [broken, setBroken] = useState(false);
  const initial = (user.name || user.email).trim()[0]?.toUpperCase() ?? '?';
  const style = { width: size, height: size, fontSize: Math.round(size * 0.45) };
  return user.picture && !broken
    ? <img className="avatar" style={style} src={user.picture} alt="" referrerPolicy="no-referrer" onError={() => setBroken(true)} />
    : <span className="avatar" style={style} aria-hidden="true">{initial}</span>;
}

const SHORTCUTS: Array<[string, string]> = [
  ['Ctrl K', 'Find a file in the repository'], ['/', 'Focus the chat box'], ['Enter', 'Send the question'],
  ['Shift Enter', 'New line in the chat box'], ['Esc', 'Stop the answer / close dialogs'], ['?', 'Show workspace help'],
];

export function UserMenu() {
  const { enabled, user, signOut } = useAuth();
  const [open, setOpen] = useState(false);
  const [info, setInfo] = useState<AccountInfo | null>(null);
  const [theme, setTheme] = useState<ThemeChoice>('system');
  const [shortcuts, setShortcuts] = useState(false);
  const [copied, setCopied] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    setTheme(readThemeChoice());
    authApi.me().then(setInfo).catch(() => undefined); // refresh the numbers every time the menu opens
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey); };
  }, [open]);

  if (!enabled || !user) return null;
  const close = () => setOpen(false);
  const pickTheme = (t: ThemeChoice) => { applyTheme(t); setTheme(t); };
  const copyEmail = async () => {
    try { await navigator.clipboard.writeText(user.email); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* ignore */ }
  };
  const st = info?.stats;
  const stats: Array<[string, number | undefined, string]> = [
    ['Repositories', st?.repositories, '/repos'], ['Chats', st?.conversations, '/repos'],
    ['Questions', st?.questions, '/repos'], ['Reviews', st?.reviews, '/reviews'],
  ];

  return (
    <div className="user-menu" ref={ref}>
      <button type="button" className={`user-btn${open ? ' is-open' : ''}`} onClick={() => setOpen(!open)} aria-expanded={open} aria-haspopup="menu" aria-label={`Account menu for ${user.email}`}>
        <Avatar user={user} />
      </button>
      {open ? (
        <div className="user-pop" role="menu" aria-label="Account">
          <div className="acct-head">
            <Avatar user={user} size={44} />
            <div style={{ minWidth: 0, flex: 1 }}>
              <div className="who">{user.name || user.email}</div>
              <button type="button" className="mail mail-copy" onClick={() => void copyEmail()} title="Copy email">
                {copied ? <><Icon name="check" size={12} /> Copied</> : user.email}
              </button>
              <span className="chip acct-chip"><Icon name="check" size={11} />Google account</span>
            </div>
          </div>

          <div className="acct-stats">
            {stats.map(([label, n, href]) => (
              <Link key={label} href={href} className="acct-stat" onClick={close} role="menuitem">
                <b>{n === undefined ? <span className="skeleton acct-skel" /> : formatNumber(n)}</b><span>{label}</span>
              </Link>
            ))}
          </div>

          <div className="acct-section">
            <Link href="/repos" className="acct-item" role="menuitem" onClick={close}><Icon name="folder" />Dashboard</Link>
            <Link href="/#analyze" className="acct-item" role="menuitem" onClick={close}><Icon name="plus" />Analyze a repository</Link>
            <Link href="/reviews" className="acct-item" role="menuitem" onClick={close}><Icon name="commit" />Code reviews</Link>
            <button type="button" className="acct-item" role="menuitem" onClick={() => { close(); setShortcuts(true); }}><Icon name="keyboard" />Keyboard shortcuts</button>
          </div>

          <div className="acct-section">
            <div className="acct-label">Appearance</div>
            <div className="seg" role="radiogroup" aria-label="Theme">
              {(['light', 'dark', 'system'] as const).map((t) => (
                <button key={t} type="button" role="radio" aria-checked={theme === t} onClick={() => pickTheme(t)}>
                  <Icon name={t === 'light' ? 'sun' : t === 'dark' ? 'moon' : 'sliders'} size={14} />{t[0].toUpperCase() + t.slice(1)}
                </button>
              ))}
            </div>
          </div>

          <div className="acct-section">
            <button type="button" role="menuitem" className="acct-item acct-signout" onClick={() => { close(); void signOut(); }}><Icon name="logout" />Sign out</button>
          </div>
          {info?.member_since ? (
            <p className="acct-foot">Member since {new Date(info.member_since).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}
              {info.last_login ? <> · signed in {relativeTime(info.last_login)}</> : null}</p>
          ) : null}
        </div>
      ) : null}
      {/* Portal: the header's backdrop-filter would otherwise trap and clip this fixed-position dialog. */}
      {shortcuts ? createPortal(<Dialog open onClose={() => setShortcuts(false)} title="Keyboard shortcuts">
        <table className="kbd-table"><tbody>
          {SHORTCUTS.map(([k, d]) => <tr key={k}><td>{k.split(' ').map((x) => <kbd key={x}>{x}</kbd>)}</td><td>{d}</td></tr>)}
        </tbody></table>
      </Dialog>, document.body) : null}
    </div>
  );
}

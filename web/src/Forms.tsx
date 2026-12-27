import { type FormEvent, type ReactNode, useEffect, useRef, useState } from 'react';
import { type Options, type User, DIET_LABEL, api, label } from './api.ts';
import { ThemeButton } from './theme.tsx';

export function useSubmit(action: (form: FormData) => Promise<void>) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try { await action(form); } catch (e) { setError((e as Error).message); }
    setBusy(false);
  };
  return { onSubmit, error, busy };
}

const profileFrom = (form: FormData) => ({
  name: form.get('name'), city: form.get('city'), address: form.get('address'), diet: form.get('diet'),
  allergens: form.getAll('allergens'), budget: Number(form.get('budget')) || null,
});

export function AllergenPicker({ allergens, chosen }: { allergens: string[]; chosen: string[] }) {
  return (
    <fieldset>
      <legend>Allergies</legend>
      <div className="checks">
        {allergens.map((allergen) => (
          <label key={allergen} className="check">
            <input type="checkbox" name="allergens" value={allergen} defaultChecked={chosen.includes(allergen)} />
            <span>{label(allergen)}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function ProfileFields({ options, user }: { options: Options; user?: User }) {
  return (
    <>
      <label>Name<input name="name" required maxLength={60} defaultValue={user?.name} autoComplete="name" /></label>
      <div className="pair">
        <label>City<select name="city" defaultValue={user?.city}>{options.cities.map((city) => <option key={city}>{city}</option>)}</select></label>
        <label>Budget per order, ₹<input name="budget" type="number" min={1} max={100000} defaultValue={user ? user.budget ?? '' : 500} placeholder="No limit" /></label>
      </div>
      <label>Delivery address<input name="address" required minLength={5} maxLength={200} defaultValue={user?.address} autoComplete="street-address" /></label>
      <label>Diet<select name="diet" defaultValue={user?.diet ?? 'veg'}>{options.diets.map((diet) => <option key={diet} value={diet}>{DIET_LABEL[diet]}</option>)}</select></label>
      <AllergenPicker allergens={options.allergens} chosen={user?.allergens ?? []} />
    </>
  );
}

export function AuthPage({ options, onUser }: { options: Options; onUser: (user: User) => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('signup');
  const { onSubmit, error, busy } = useSubmit(async (form) => {
    const credentials = { email: form.get('email'), password: form.get('password') };
    onUser((await api(`/auth/${mode}`, mode === 'signup' ? { ...credentials, ...profileFrom(form) } : credentials)).user);
  });
  return (
    <main className="auth">
      <section className="pitch">
        <p className="wordmark">Twiggy</p>
        <h1>Say what you're craving. Genie handles the rest.</h1>
        <p>Tell Genie about your diet and allergies once. Every dish is checked before it reaches your cart, and nothing is ordered until you say yes.</p>
        <blockquote>“Order something spicy under ₹300 that arrives in 30 minutes, no peanuts.”</blockquote>
        <ThemeButton />
      </section>
      <form onSubmit={onSubmit} className="card">
        <div className="tabs" role="tablist">
          <button type="button" role="tab" aria-selected={mode === 'signup'} onClick={() => setMode('signup')}>Create account</button>
          <button type="button" role="tab" aria-selected={mode === 'login'} onClick={() => setMode('login')}>Log in</button>
        </div>
        <label>Email<input name="email" type="email" required autoComplete="email" /></label>
        <label>Password<input name="password" type="password" required minLength={mode === 'signup' ? 8 : 1} autoComplete={mode === 'signup' ? 'new-password' : 'current-password'} placeholder={mode === 'signup' ? 'At least 8 characters' : ''} /></label>
        {mode === 'signup' && <ProfileFields options={options} />}
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{mode === 'signup' ? 'Create account' : 'Log in'}</button>
      </form>
    </main>
  );
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return (
    <dialog ref={ref} onClose={onClose} aria-label={title}>
      <header><h2>{title}</h2><button className="quiet" onClick={() => ref.current?.close()}>Close</button></header>
      {children}
    </dialog>
  );
}

export function ProfileDialog({ options, user, onUser, onClose }: { options: Options; user: User; onUser: (user: User) => void; onClose: () => void }) {
  const { onSubmit, error, busy } = useSubmit(async (form) => {
    onUser((await api('/me', profileFrom(form), 'PUT')).user);
    onClose();
  });
  return (
    <Dialog title="Your profile" onClose={onClose}>
      <form onSubmit={onSubmit}>
        <ProfileFields options={options} user={user} />
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>Save profile</button>
      </form>
    </Dialog>
  );
}

export function ConnectDialog({ onClose }: { onClose: () => void }) {
  const [token, setToken] = useState('');
  const [error, setError] = useState('');
  const [cancelled, setCancelled] = useState(false);
  const url = `${location.origin}/mcp`;
  const config = JSON.stringify({ mcpServers: { twiggy: { command: 'npx', args: ['-y', 'mcp-remote', url, '--header', 'Authorization:${TWIGGY_AUTH}'], env: { TWIGGY_AUTH: `Bearer ${token}` } } } }, null, 2);
  const cursor = JSON.stringify({ mcpServers: { twiggy: { url, headers: { Authorization: `Bearer ${token}` } } } }, null, 2);
  return (
    <Dialog title="Use Twiggy from Claude or Cursor" onClose={onClose}>
      <p>Any MCP client can order for you with the same tools and safety checks. The token acts as you for 1 day, so keep it private.</p>
      <p>Endpoint: <code>{url}</code></p>
      {token ? (
        <>
          <h3>Claude Desktop: claude_desktop_config.json</h3><pre>{config}</pre>
          <h3>Cursor: .cursor/mcp.json</h3><pre>{cursor}</pre>
        </>
      ) : <button className="primary" onClick={() => api('/tokens', {}).then((r) => { setToken(r.token); setCancelled(false); }, (e) => setError(e.message))}>Create a token</button>}
      <p>Shared a token by mistake? Cancel them all. This also logs you out on your other devices.</p>
      <button className="quiet" onClick={() => api('/tokens', undefined, 'DELETE').then(() => { setToken(''); setCancelled(true); }, (e) => setError(e.message))}>Cancel all tokens</button>
      {cancelled && <p role="status">All tokens are cancelled.</p>}
      {error && <p className="error" role="alert">{error}</p>}
    </Dialog>
  );
}

import { type FormEvent, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";

import { api, errorMessage } from "../api/client";
import type { User } from "../api/types";
import { useAuth } from "../app/auth";
import { OctoLabMark, OctomiroLogo } from "../components/Brand";

/** Only same-site paths; never another origin or the sign-in page itself. */
export function safeNext(candidate: string | null): string {
  const value = candidate || "/";
  if (!value.startsWith("/") || value.startsWith("//") || value === "/login") return "/";
  return value;
}

/** The first page: a brand pane and the sign-in card, as on the YOLO platform. */
export function LoginPage() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { setUser } = useAuth();

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const { user } = await api<{ user: User }>("/api/auth/login", {
        method: "POST", body: { email: email.trim(), password, remember }, redirectOn401: false,
      });
      setPassword("");
      setUser(user);
      navigate(safeNext(params.get("next")), { replace: true });
    } catch (failure) {
      setError(errorMessage(failure) || "Unable to sign in. Try again later.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="ls-login">
      <aside className="ls-brand">
        <div className="ls-brand-main">
          <OctoLabMark size={170} className="ls-mark" />
          <h2 className="ls-product">Dinomaly</h2>
          <p>Train anomaly-detection models on your own images</p>
        </div>
        <div className="ls-note">
          <strong>One shared workspace.</strong> Prepare datasets, queue training on the GPU, follow every
          session and evaluate checkpoints. Every run shows who started it.
        </div>
        <div className="ls-foot"><OctomiroLogo width={120} /></div>
        <div className="ls-blocks" aria-hidden="true"><i /><i /><i /><i /></div>
      </aside>
      <main className="ls-form-pane">
        <div className="ls-mobile-logo">
          <OctoLabMark size={96} className="ls-mark" />
          <span className="ls-product">Dinomaly</span>
        </div>
        <form id="login-form" className="ls-card" onSubmit={submit} aria-label="Sign in">
          <h1>Sign in</h1>
          <label htmlFor="email">E-mail address</label>
          <input id="email" name="email" type="text" inputMode="email" autoComplete="username" required autoFocus
            value={email} onChange={(event) => setEmail(event.target.value)} />
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required
            value={password} onChange={(event) => setPassword(event.target.value)} />
          <label className="ls-check" htmlFor="remember">
            <input id="remember" type="checkbox" checked={remember} onChange={(event) => setRemember(event.target.checked)} />
            <span>Keep me signed in on this browser</span>
          </label>
          {error && <div className="ls-error" id="login-error" role="alert">{error}</div>}
          <button id="login-submit" type="submit" className="ls-submit" disabled={busy || !email.trim() || !password}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <p className="ls-under">No account? Ask your administrator to create one for you.</p>
        <div className="ls-mobile-foot"><OctomiroLogo width={110} /></div>
      </main>
    </div>
  );
}

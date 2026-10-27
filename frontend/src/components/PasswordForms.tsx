import { type FormEvent, useState } from "react";

import { api } from "../api/client";
import type { User } from "../api/types";
import { useAuth } from "../app/auth";
import { ErrorNotice, Notice } from "./Notice";

const MIN = 8;

export function passwordHint(next: string, confirm: string): string | null {
  if (next && next.length < MIN) return `Use at least ${MIN} characters.`;
  if (confirm && next !== confirm) return "The two new passwords are not the same.";
  return null;
}

/** Current + new + confirmation. On the My account page, and in `forced` form in the blocking dialog. */
export function ChangePasswordForm({ forced = false }: { forced?: boolean }) {
  const { setUser } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const hint = passwordHint(next, confirm);
  const ready = !!current && next.length >= MIN && next === confirm && !busy;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const { user } = await api<{ user: User }>("/api/auth/password", {
        method: "POST", body: { currentPassword: current, newPassword: next, confirmPassword: confirm },
      });
      setCurrent("");
      setNext("");
      setConfirm("");
      setSaved(true);
      setUser(user);
    } catch (failure) {
      setError(failure);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="password-form" onSubmit={submit} aria-label="Change password">
      <label htmlFor="pw-cur">{forced ? "Temporary password (the one you just signed in with)" : "Current password"}</label>
      <input id="pw-cur" type="password" autoComplete="current-password" value={current} autoFocus={forced}
        onChange={(event) => setCurrent(event.target.value)} />
      <label htmlFor="pw-new">New password</label>
      <input id="pw-new" type="password" autoComplete="new-password" value={next} aria-describedby="pw-hint"
        onChange={(event) => setNext(event.target.value)} />
      <p id="pw-hint" className="hint">8 to 128 characters, different from the current password and from your e-mail.</p>
      <label htmlFor="pw-conf">Confirm the new password</label>
      <input id="pw-conf" type="password" autoComplete="new-password" value={confirm}
        aria-invalid={!!hint && !!confirm} onChange={(event) => setConfirm(event.target.value)} />
      {hint && <p className="hint hint-bad" role="status">{hint}</p>}
      <ErrorNotice error={error} />
      {saved && !forced && <Notice kind="ok">Your password was changed. Your other sessions were signed out.</Notice>}
      <button type="submit" disabled={!ready} className={forced ? "wide" : undefined}>
        {busy ? "Saving…" : forced ? "Save my new password" : "Change password"}
      </button>
    </form>
  );
}

/** Blocks the whole interface until the person has chosen their own password. No close button on purpose. */
export function ForcedPasswordModal() {
  const { user, signOut } = useAuth();
  if (!user?.mustChangePassword) return null;
  return (
    <div className="cm-overlay">
      <div className="cm-modal forced-password" role="dialog" aria-modal="true" aria-labelledby="pw-title">
        <h2 id="pw-title">Choose your new password</h2>
        <p>
          <strong>{user.email}</strong>: your administrator gave you a temporary password. Set your own now;
          you will use it from your next sign-in on.
        </p>
        <ChangePasswordForm forced />
        <p className="forced-out"><button className="linklike" type="button" onClick={signOut}>Sign out instead</button></p>
      </div>
    </div>
  );
}

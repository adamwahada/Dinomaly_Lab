import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { LoginSessionInfo } from "../api/types";
import { useAuth } from "../app/auth";
import { ErrorNotice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import { ChangePasswordForm } from "../components/PasswordForms";
import { formatDate } from "../lib/format";

export function deviceName(agent: string | null): string {
  if (!agent) return "Unknown device";
  const browser = /Edg\//.test(agent) ? "Edge" : /Chrome\//.test(agent) ? "Chrome" : /Firefox\//.test(agent) ? "Firefox"
    : /Safari\//.test(agent) ? "Safari" : "Browser";
  const system = /Windows/.test(agent) ? "Windows" : /Mac OS/.test(agent) ? "macOS" : /Android/.test(agent) ? "Android"
    : /iPhone|iPad/.test(agent) ? "iOS" : /Linux/.test(agent) ? "Linux" : "";
  return system ? `${browser} on ${system}` : browser;
}

export function AccountPage() {
  const { user } = useAuth();
  const [sessions, setSessions] = useState<LoginSessionInfo[] | null>(null);
  const [error, setError] = useState<unknown>(null);

  const reload = useCallback(async () => {
    try {
      setSessions((await api<{ sessions: LoginSessionInfo[] }>("/api/auth/sessions")).sessions);
    } catch (failure) {
      setError(failure);
    }
  }, []);
  useEffect(() => { void reload(); }, [reload]);

  async function end(id: number) {
    setError(null);
    try {
      await api(`/api/auth/sessions/${id}`, { method: "DELETE" });
      await reload();
    } catch (failure) {
      setError(failure);
    }
  }

  if (!user) return null;
  return (
    <>
      <PageHeader title="My account" note="Your sign-in, password and the devices you are signed in on." />
      <main className="account-page">
        <section className="card" aria-labelledby="h-me">
          <h2 id="h-me">Profile</h2>
          <dl className="kv">
            <dt>E-mail (sign-in)</dt><dd>{user.email}</dd>
            <dt>Name</dt><dd>{user.name}</dd>
            <dt>Role</dt><dd>{user.isAdmin ? "Administrator" : "Member"}</dd>
            <dt>Last sign-in</dt><dd>{formatDate(user.lastLoginAt) || "–"}</dd>
          </dl>
        </section>
        <div className="grid">
          <section className="card" aria-labelledby="h-pw">
            <h2 id="h-pw">Change password</h2>
            <ChangePasswordForm />
          </section>
          <section className="card" aria-labelledby="h-sessions">
            <h2 id="h-sessions">Where you are signed in</h2>
            <p className="meta">A sign-in lasts at most 7 days, and ends after 3 days without use.</p>
            <ErrorNotice error={error} />
            {!sessions ? <p className="meta" role="status">Loading sessions…</p> : (
              <table className="users-table">
                <thead><tr><th>Device</th><th>Last used</th><th /></tr></thead>
                <tbody>
                  {sessions.map((session) => (
                    <tr key={session.id}>
                      <td>
                        {deviceName(session.userAgent)}
                        {session.current && <> <span className="badge b-ok">This session</span></>}
                        <div className="meta">{session.ip ?? ""}{session.persistent ? "" : " · until the browser closes"}</div>
                      </td>
                      <td className="meta">{formatDate(session.lastSeenAt) || "–"}</td>
                      <td className="row-actions-cell">
                        {!session.current && (
                          <button type="button" className="secondary small" onClick={() => void end(session.id)}
                            aria-label={`Sign out ${deviceName(session.userAgent)} from ${session.ip ?? "unknown address"}`}>
                            Sign out
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
        </div>
      </main>
    </>
  );
}

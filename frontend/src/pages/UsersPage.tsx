import { useCallback, useEffect, useState } from "react";

import { api } from "../api/client";
import type { AdminUser } from "../api/types";
import { useAuth } from "../app/auth";
import { AccessDialog } from "../components/AccessDialog";
import { useLatest, useLive } from "../app/live";
import { ConfirmModal } from "../components/ConfirmModal";
import { IconButton } from "../components/Icons";
import { ErrorNotice, Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import { useToast } from "../components/ToastProvider";
import { formatDate } from "../lib/format";

const WORDS = ["river", "maple", "copper", "falcon", "harbor", "violet", "granite", "meadow", "lantern", "orchid"];

/** A temporary password easy to read out: word-word-1234. */
export function suggestPassword(): string {
  const pick = () => WORDS[Math.floor(Math.random() * WORDS.length)];
  return `${pick()}-${pick()}-${Math.floor(1000 + Math.random() * 9000)}`;
}

type Handover = { email: string; password: string; what: "created" | "reset" };
type Pending = { kind: "reset" | "delete"; user: AdminUser; password: string };

/** Administrators only: accounts are created here; nobody signs up on their own. */
export function UsersPage() {
  const { user: me } = useAuth();
  const toast = useToast();
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [creationOn, setCreationOn] = useState<boolean | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [handover, setHandover] = useState<Handover | null>(null);
  // Per account: how many clients / projects an administrator has taken away (absent: full access).
  const [restrictions, setRestrictions] = useState<Record<string, { clients: number; projects: number }>>({});
  const [accessFor, setAccessFor] = useState<AdminUser | null>(null);

  const latest = useLatest();
  const reload = useCallback(async () => {
    const ticket = latest.take();
    try {
      const [list, settings, access] = await Promise.all([
        api<{ users: AdminUser[] }>("/api/admin/users"),
        api<{ userCreationEnabled: boolean }>("/api/admin/settings"),
        api<{ access: Record<string, { clients: number; projects: number }> }>("/api/admin/access"),
      ]);
      if (!latest.isLatest(ticket)) return;
      setUsers(list.users);
      setCreationOn(settings.userCreationEnabled);
      setRestrictions(access.access);
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(failure);
    }
  }, [latest]);
  useEffect(() => { void reload(); }, [reload]);
  // Another administrator added, changed or removed an account, or changed someone's access: reload; open dialogs stay.
  useLive((event) => event.type.startsWith("user.") || event.type.startsWith("access."), () => void reload());

  // ---- add a user (a dialog)
  const [adding, setAdding] = useState(false);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [isAdmin, setIsAdmin] = useState(false);
  const [addBusy, setAddBusy] = useState(false);
  const [addError, setAddError] = useState("");
  function openAdd() {
    setEmail(""); setName(""); setPassword(suggestPassword()); setIsAdmin(false); setAddError(""); setAdding(true);
  }
  async function create() {
    setAddBusy(true);
    setAddError("");
    try {
      const { user } = await api<{ user: AdminUser }>("/api/admin/users", {
        method: "POST", body: { email, password, name: name.trim(), isAdmin },
      });
      setHandover({ email: user.email, password, what: "created" });
      setAdding(false);
      toast(`Account created for ${user.email}`);
      await reload();
    } catch (failure) {
      setAddError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setAddBusy(false);
    }
  }

  // ---- reset a password / delete an account (the same dialog)
  const [pending, setPending] = useState<Pending | null>(null);
  const [pendingBusy, setPendingBusy] = useState(false);
  const [pendingError, setPendingError] = useState("");
  async function runPending() {
    if (!pending) return;
    const { kind, user, password: temporary } = pending;
    setPendingBusy(true);
    setPendingError("");
    try {
      if (kind === "reset") {
        await api(`/api/admin/users/${user.id}/password`, { method: "POST", body: { password: temporary } });
        setHandover({ email: user.email, password: temporary, what: "reset" });
        toast(`Password reset: ${user.email} must choose a new one at the next sign-in`);
      } else {
        await api(`/api/admin/users/${user.id}`, { method: "DELETE" });
        toast(`Account ${user.email} deleted`);
      }
      setPending(null);
      await reload();
    } catch (failure) {
      setPendingError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setPendingBusy(false);
    }
  }

  async function toggleBan(user: AdminUser) {
    setError(null);
    try {
      await api(`/api/admin/users/${user.id}`, { method: "PATCH", body: { isActive: !user.isActive } });
      toast(`${user.email} ${user.isActive ? "banned" : "unbanned"}`);
      await reload();
    } catch (failure) {
      setError(failure);
    }
  }

  async function toggleCreation() {
    if (creationOn === null) return;
    const next = !creationOn;
    setError(null);
    setCreationOn(next); // show the change at once; undone if the server refuses
    try {
      await api("/api/admin/settings", { method: "PATCH", body: { userCreationEnabled: next } });
    } catch (failure) {
      setCreationOn(!next);
      setError(failure);
    }
  }

  return (
    <>
      <PageHeader title="Users" note="Accounts are created here only; nobody can sign up on their own.">
        <label className="check">
          <input type="checkbox" checked={creationOn ?? true} onChange={toggleCreation} disabled={creationOn === null} />
          Allow creating accounts
        </label>
        <button type="button" onClick={openAdd} disabled={!creationOn}>Add user</button>
      </PageHeader>
      <main className="account-page">
        <ErrorNotice error={error} />
        {creationOn === false && <Notice kind="warn">Creating accounts is switched off. Existing accounts are not affected.</Notice>}
        {handover && (
          <Notice kind="ok">
            {handover.what === "created" ? "Account " : "New temporary password for "}
            <strong>{handover.email}</strong>
            {handover.what === "created" ? " created. Give them this temporary password: " : ": "}
            <span className="mono">{handover.password}</span>. They will be asked to choose their own at
            the {handover.what === "created" ? "first" : "next"} sign-in.
          </Notice>
        )}
        <section className="card" aria-labelledby="h-accounts">
          <h2 id="h-accounts">Accounts</h2>
          {!users ? <p className="meta" role="status">Loading accounts…</p> : (
            <table className="users-table">
              <thead><tr><th>Account</th><th>Role</th><th>State</th><th>Access</th><th>Last sign-in</th><th /></tr></thead>
              <tbody>
                {users.map((user) => {
                  const self = user.id === me?.id;
                  return (
                    <tr key={user.id}>
                      <td><strong>{user.name}</strong>{self && <span className="meta"> (you)</span>}<div className="meta">{user.email}</div></td>
                      <td>{user.isAdmin ? <span className="badge b-admin">Administrator</span> : "Member"}</td>
                      <td>
                        {!user.isActive ? <span className="badge b-bad">Banned</span>
                          : user.mustChangePassword ? <span className="badge b-warn">Must set a password</span>
                            : <span className="badge b-ok">Active</span>}
                      </td>
                      <td>
                        {user.isAdmin ? <span className="meta">Everything</span> : restrictions[String(user.id)] ? (
                          <span className="badge b-warn" data-tip="Restricted" data-tip-hint={`${restrictions[String(user.id)].clients} client(s) and ${restrictions[String(user.id)].projects} project(s) taken away.`}>
                            Restricted
                          </span>
                        ) : <span className="badge b-ok">All projects</span>}
                      </td>
                      <td className="meta">{formatDate(user.lastLoginAt) || "–"}</td>
                      <td className="row-actions-cell">
                        <span className="row-actions">
                          {!user.isAdmin && (
                            <IconButton icon="lock" label={`Choose the projects ${user.email} may use`} tip="Project access"
                              hint="Choose which clients and projects this account can open."
                              onClick={() => setAccessFor(user)} />
                          )}
                          <IconButton icon="key" label={`Reset password of ${user.email}`} tip="Reset password"
                            hint="Set a temporary password. They choose their own at the next sign-in."
                            onClick={() => { setPendingError(""); setPending({ kind: "reset", user, password: suggestPassword() }); }} />
                          {!self && (
                            <IconButton icon={user.isActive ? "ban" : "unban"} label={`${user.isActive ? "Ban" : "Unban"} ${user.email}`}
                              tip={user.isActive ? "Ban account" : "Unban account"}
                              hint={user.isActive ? "Block sign-in and end their sessions." : "Let them sign in again."}
                              onClick={() => void toggleBan(user)} />
                          )}
                          {!self && (
                            <IconButton icon="trash" danger label={`Delete account ${user.email}`} tip="Delete account"
                              hint="Remove the account for good. Their work stays."
                              onClick={() => { setPendingError(""); setPending({ kind: "delete", user, password: "" }); }} />
                          )}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      </main>

      <AccessDialog user={accessFor} onClose={() => setAccessFor(null)} onSaved={() => void reload()} />

      <ConfirmModal open={adding} icon="userplus" tone="primary" focusField title="Add a user" confirmLabel="Create account"
        loading={addBusy} loadingLabel="Creating…" confirmDisabled={!email.trim() || password.length < 8}
        error={addError} onCancel={() => setAdding(false)} onConfirm={create}
        message="They sign in with this e-mail and the temporary password, and must choose their own password at their first sign-in.">
        <div>
          <label htmlFor="nu-email">E-mail (the login)</label>
          <input id="nu-email" type="text" value={email} placeholder="name@company" autoComplete="off"
            onChange={(event) => setEmail(event.target.value)} />
          <div className="cm-hint">Any unique name@something works; it does not have to be a real address.</div>
        </div>
        <div>
          <label htmlFor="nu-name">Display name <span className="cm-optional">(optional)</span></label>
          <input id="nu-name" type="text" value={name} autoComplete="off" onChange={(event) => setName(event.target.value)} />
        </div>
        <div>
          <label htmlFor="nu-pw">Temporary password</label>
          <input id="nu-pw" type="text" value={password} autoComplete="off" onChange={(event) => setPassword(event.target.value)} />
        </div>
        <label className="cm-check" htmlFor="nu-admin">
          <input id="nu-admin" type="checkbox" checked={isAdmin} onChange={(event) => setIsAdmin(event.target.checked)} /> Administrator
        </label>
      </ConfirmModal>

      <ConfirmModal open={pending?.kind === "reset"} icon="key" focusField title="Reset password?" confirmLabel="Reset password"
        loading={pendingBusy} loadingLabel="Resetting…" confirmDisabled={(pending?.password.length ?? 0) < 8}
        error={pendingError} onCancel={() => setPending(null)} onConfirm={runPending}
        message={<>The password of <strong>{pending?.user.email}</strong> is replaced by the temporary one below. They are signed out everywhere and must choose a new password at their next sign-in.</>}>
        <div>
          <label htmlFor="rp-pw">Temporary password</label>
          <input id="rp-pw" type="text" value={pending?.password ?? ""} autoComplete="off"
            onChange={(event) => pending && setPending({ ...pending, password: event.target.value })} />
        </div>
      </ConfirmModal>

      <ConfirmModal open={pending?.kind === "delete"} title={`Delete account ${pending?.user.email ?? ""}?`}
        confirmLabel="Delete" loading={pendingBusy} loadingLabel="Deleting…" error={pendingError}
        onCancel={() => setPending(null)} onConfirm={runPending}
        message="They can no longer sign in and all their sessions end. Their e-mail becomes free again; what they did keeps their name." />
    </>
  );
}

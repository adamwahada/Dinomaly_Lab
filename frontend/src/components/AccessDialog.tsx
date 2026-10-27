import { useEffect, useMemo, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { AccessMatrix, AdminUser } from "../api/types";
import { Modal } from "./Modal";
import { useToast } from "./ToastProvider";

/** An administrator chooses which clients and projects an account may use. Everything is allowed by default;
 * unticking a client takes away all its projects (also ones added later), unticking a project only that one.
 * The account then neither sees them nor can open them by link: the server refuses. */
export function AccessDialog({ user, onClose, onSaved }: { user: AdminUser | null; onClose: () => void; onSaved: () => void }) {
  const toast = useToast();
  const [matrix, setMatrix] = useState<AccessMatrix | null>(null);
  const [deniedClients, setDeniedClients] = useState<Set<number>>(new Set());
  const [deniedProjects, setDeniedProjects] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setMatrix(null);
    if (!user) return;
    api<AccessMatrix>(`/api/admin/users/${user.id}/access`)
      .then((loaded) => {
        setMatrix(loaded);
        setDeniedClients(new Set(loaded.clients.filter((client) => client.denied).map((client) => client.id)));
        setDeniedProjects(new Set(loaded.clients.flatMap((client) => client.projects.filter((p) => p.denied).map((p) => p.id))));
      })
      .catch((failure) => { toast(errorMessage(failure), { tone: "warn" }); onClose(); });
  }, [user]); // eslint-disable-line react-hooks/exhaustive-deps -- load once per opened user

  const totals = useMemo(() => {
    const all = matrix?.clients.flatMap((client) => client.projects.map((p) => ({ id: p.id, client: client.id }))) ?? [];
    const allowed = all.filter((p) => !deniedClients.has(p.client) && !deniedProjects.has(p.id)).length;
    return { all: all.length, allowed };
  }, [matrix, deniedClients, deniedProjects]);

  const flip = <T,>(set: Set<T>, value: T) => { const next = new Set(set); if (next.has(value)) next.delete(value); else next.add(value); return next; };

  async function save() {
    if (!user) return;
    setBusy(true);
    try {
      await api(`/api/admin/users/${user.id}/access`, {
        method: "PUT", body: { deniedClients: [...deniedClients], deniedProjects: [...deniedProjects] },
      });
      toast(`Access of ${user.name} saved`);
      onSaved();
      onClose();
    } catch (failure) {
      toast(errorMessage(failure), { tone: "warn" });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="access-dialog" open={Boolean(user)} onClose={onClose} title={user ? `Access of ${user.name}` : "Access"}
      meta={user?.email ?? ""}>
      {!matrix ? <p className="meta" role="status">Loading…</p> : matrix.clients.length === 0 ? (
        <p className="meta">There are no clients yet; everything created later is open to this account.</p>
      ) : (
        <>
          <p className="meta" id="access-summary">
            {totals.allowed === totals.all ? "Can use every project." : `Can use ${totals.allowed} of ${totals.all} projects.`}
            {" "}Ticked means allowed.
          </p>
          <ul className="access-tree">
            {matrix.clients.map((client) => {
              const clientDenied = deniedClients.has(client.id);
              return (
                <li key={client.id}>
                  <label className="access-client">
                    <input type="checkbox" checked={!clientDenied} aria-label={`Client ${client.name}`}
                      onChange={() => setDeniedClients(flip(deniedClients, client.id))} />
                    <strong>{client.name}</strong>
                    {client.status === "archived" && <span className="badge b-warn">Archived</span>}
                    <span className="meta">{clientDenied ? "no access to any of its projects" : `${client.projects.length} project(s)`}</span>
                  </label>
                  {client.projects.length > 0 && (
                    <ul>
                      {client.projects.map((project) => (
                        <li key={project.id}>
                          <label className="access-project">
                            <input type="checkbox" checked={!clientDenied && !deniedProjects.has(project.id)} disabled={clientDenied}
                              aria-label={`Project ${project.name} of ${client.name}`}
                              onChange={() => setDeniedProjects(flip(deniedProjects, project.id))} />
                            {project.name}
                            {project.status === "archived" && <span className="badge b-warn">Archived</span>}
                          </label>
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
      <div className="actions">
        <button type="button" className="secondary" disabled={!matrix || busy || (deniedClients.size === 0 && deniedProjects.size === 0)}
          onClick={() => { setDeniedClients(new Set()); setDeniedProjects(new Set()); }}>Allow everything</button>
        <button type="button" className="secondary" onClick={onClose}>Cancel</button>
        <button type="button" id="access-save" disabled={!matrix || busy} onClick={() => void save()}>{busy ? "Saving…" : "Save"}</button>
      </div>
    </Modal>
  );
}

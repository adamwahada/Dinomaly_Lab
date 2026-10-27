import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { Client, Project, RecordStatus } from "../api/types";
import { ConfirmModal } from "./ConfirmModal";

/** Create / edit dialogs for clients and projects. New records are always Active; the status is
 * only offered when editing. Errors from the server stay inside the dialog. */

const NAME_MAX = 120;

function nameProblem(name: string): string {
  const trimmed = name.trim();
  if (!trimmed) return "Enter a name.";
  if (trimmed.length > NAME_MAX) return `Names are at most ${NAME_MAX} characters.`;
  return "";
}

function Fields({ prefix, name, setName, description, setDescription, status, setStatus, touched, nameLabel }: {
  prefix: string; name: string; setName: (value: string) => void; description: string;
  setDescription: (value: string) => void; status?: RecordStatus; setStatus?: (value: RecordStatus) => void;
  touched: boolean; nameLabel: string;
}) {
  const problem = touched ? nameProblem(name) : "";
  return (
    <>
      <div>
        <label htmlFor={`${prefix}-name`}>{nameLabel}</label>
        <input id={`${prefix}-name`} type="text" value={name} maxLength={NAME_MAX} autoComplete="off" required
          aria-invalid={Boolean(problem)} aria-describedby={problem ? `${prefix}-name-error` : undefined}
          onChange={(event) => setName(event.target.value)} />
        {problem && <div className="cm-hint hint-bad" id={`${prefix}-name-error`}>{problem}</div>}
      </div>
      <div>
        <label htmlFor={`${prefix}-description`}>Description <span className="cm-optional">(optional)</span></label>
        <textarea id={`${prefix}-description`} rows={3} maxLength={4000} value={description}
          onChange={(event) => setDescription(event.target.value)} />
      </div>
      {status && setStatus && (
        <div>
          <label htmlFor={`${prefix}-status`}>Status</label>
          <select id={`${prefix}-status`} value={status} onChange={(event) => setStatus(event.target.value as RecordStatus)}>
            <option value="active">Active</option>
            <option value="archived">Archived</option>
          </select>
          {status === "archived" && (
            <div className="cm-hint">Archived records stay visible with all their history, but take no new datasets or runs.</div>
          )}
        </div>
      )}
    </>
  );
}

export function ClientModal({ open, client, onClose, onSaved }: {
  open: boolean; client: Client | null; onClose: () => void; onSaved: (client: Client) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [status, setStatus] = useState<RecordStatus>("active");
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(client?.name ?? "");
    setDescription(client?.description ?? "");
    setStatus(client?.status ?? "active");
    setTouched(false);
    setError("");
  }, [open, client]);

  async function save() {
    setTouched(true);
    if (nameProblem(name)) return;
    setBusy(true);
    setError("");
    try {
      const body = client ? { name, description, status } : { name, description };
      const { client: saved } = await api<{ client: Client }>(client ? `/api/clients/${client.id}` : "/api/clients", {
        method: client ? "PATCH" : "POST", body,
      });
      onSaved(saved);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ConfirmModal open={open} icon="building" tone="primary" focusField title={client ? "Edit client" : "Create a client"}
      confirmLabel={client ? "Save" : "Create client"} loading={busy} loadingLabel="Saving…" error={error}
      onCancel={onClose} onConfirm={save}
      message={client ? "The client's folder on the server keeps its name, so files never move."
        : "New clients are Active. Their projects hold the datasets, checkpoints and training runs."}>
      <Fields prefix="client" nameLabel="Client name" name={name} setName={(value) => { setName(value); setTouched(true); }}
        description={description} setDescription={setDescription} touched={touched}
        status={client ? status : undefined} setStatus={client ? setStatus : undefined} />
    </ConfirmModal>
  );
}

export function ProjectModal({ open, project, clients, clientId, onClose, onSaved }: {
  open: boolean; project: Project | null; clients: Client[]; clientId?: number | null; onClose: () => void;
  onSaved: (project: Project) => void;
}) {
  const [client, setClient] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [status, setStatus] = useState<RecordStatus>("active");
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const choices = clients.filter((item) => item.status === "active" || item.id === project?.clientId);

  useEffect(() => {
    if (!open) return;
    const preset = project?.clientId ?? clientId ?? (choices.length === 1 ? choices[0].id : null);
    setClient(preset ? String(preset) : "");
    setName(project?.name ?? "");
    setDescription(project?.description ?? "");
    setStatus(project?.status ?? "active");
    setTouched(false);
    setError("");
  }, [open, project, clientId]); // eslint-disable-line react-hooks/exhaustive-deps -- reset only when it opens

  const clientProblem = touched && !client ? "Choose a client." : "";

  async function save() {
    setTouched(true);
    if (nameProblem(name) || !client) return;
    setBusy(true);
    setError("");
    try {
      const { project: saved } = project
        ? await api<{ project: Project }>(`/api/projects/${project.id}`, { method: "PATCH", body: { name, description, status } })
        : await api<{ project: Project }>("/api/projects", { method: "POST", body: { client_id: Number(client), name, description } });
      onSaved(saved);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ConfirmModal open={open} icon="folderplus" tone="primary" focusField title={project ? "Edit project" : "Create a project"}
      confirmLabel={project ? "Save" : "Create project"} loading={busy} loadingLabel="Saving…" error={error}
      onCancel={onClose} onConfirm={save}
      message={project ? `Project of ${project.clientName}. A project stays with its client.`
        : "New projects are Active. Datasets, checkpoints, experiments and runs are kept per project."}>
      <div>
        <label htmlFor="project-client">Client</label>
        <select id="project-client" value={client} required disabled={Boolean(project)} aria-invalid={Boolean(clientProblem)}
          onChange={(event) => { setClient(event.target.value); setTouched(true); }}>
          <option value="" disabled>Choose a client</option>
          {choices.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        {clientProblem && <div className="cm-hint hint-bad">{clientProblem}</div>}
        {!project && choices.length === 0 && <div className="cm-hint hint-bad">Create an active client first.</div>}
      </div>
      <Fields prefix="project" nameLabel="Project name" name={name} setName={(value) => { setName(value); setTouched(true); }}
        description={description} setDescription={setDescription} touched={touched}
        status={project ? status : undefined} setStatus={project ? setStatus : undefined} />
    </ConfirmModal>
  );
}

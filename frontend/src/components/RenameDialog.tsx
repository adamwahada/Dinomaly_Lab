import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { Project } from "../api/types";
import { Modal } from "./Modal";

/** Give a dataset or a checkpoint another name (administrators). Everything that names it follows: the runs, the
 * sessions, the evaluations and the checkpoint details, so what was used stays traceable under its new name. */

export interface RenameTarget {
  kind: "dataset" | "checkpoint";
  /** The current name (a checkpoint's includes .pth). */
  name: string;
  /** Names already taken by the others (compared without regard to case). */
  existing: string[];
}

interface RenameResult {
  name: string;
  sessions_renamed?: { from: string; to: string }[];
  sessions_kept?: { name: string; reason: string }[];
  runs?: number;
  evaluations?: number;
}

const DATASET_OK = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const CHECKPOINT_OK = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/;

export function RenameDialog({ target, project, onClose, onDone }: {
  target: RenameTarget | null;
  project: Project;
  onClose: () => void;
  onDone: (message: string) => void | Promise<void>;
}) {
  const stripped = (value: string) => (target?.kind === "checkpoint" ? value.replace(/\.pth$/i, "") : value);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const key = target ? `${target.kind}:${target.name}` : "";
  useEffect(() => {
    setName(target ? stripped(target.name) : ""); setBusy(false); setError("");
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps -- only when another asset is opened

  const finalName = target?.kind === "checkpoint" ? name.trim().replace(/\.pth$/i, "") : name.trim();
  const unchanged = target ? finalName === stripped(target.name) : true;
  const taken = target ? target.existing.some((other) => stripped(other).toLowerCase() === finalName.toLowerCase()
    && stripped(other) !== stripped(target.name)) : false;
  const valid = (target?.kind === "checkpoint" ? CHECKPOINT_OK : DATASET_OK).test(finalName);
  const problem = !finalName || unchanged ? ""
    : !valid ? `Use letters, digits, '.', '_' and '-' (up to ${target?.kind === "checkpoint" ? 80 : 64} characters).`
      : taken ? `A ${target?.kind} with this name already exists.` : "";

  async function submit() {
    if (!target) return;
    setBusy(true);
    setError("");
    try {
      const path = `/api/projects/${project.id}/${target.kind === "dataset" ? "datasets" : "checkpoints"}/${encodeURIComponent(target.name)}/rename`;
      const result = await api<RenameResult>(path, { method: "POST", body: { new_name: finalName } });
      const sessions = result.sessions_renamed?.length ? ` ${result.sessions_renamed.length} session${result.sessions_renamed.length === 1 ? "" : "s"} renamed too.` : "";
      await onDone(`${target.name} is now ${result.name}.${sessions}`);
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="rename-dialog" open={Boolean(target)} onClose={() => { if (!busy) onClose(); }} title={`Rename ${target?.name ?? ""}`}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy && finalName && !unchanged && !problem) void submit(); }}>
        <p className="meta">
          {target?.kind === "dataset"
            ? "The runs, evaluations, checkpoint details and training sessions that name this dataset are updated to the new name (sessions named after it, like "
              + `${target.name}_v1, are renamed too). Logs are kept as they were written.`
            : "The runs, sessions, evaluations and saved results that name this checkpoint are updated to the new name. The weights are not changed."}
        </p>
        <label htmlFor="rename-name">New name</label>
        <input id="rename-name" type="text" value={name} disabled={busy} autoComplete="off" maxLength={90} data-autofocus
          aria-invalid={Boolean(problem)} onChange={(event) => setName(event.target.value)} />
        {target?.kind === "checkpoint" && <p className="meta">The file keeps the .pth ending.</p>}
        {problem && <p className="warn">{problem}</p>}
        {busy && <p className="meta" role="status">Renaming and updating the records…</p>}
        {error && <p className="warn" id="rename-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="rename-confirm" disabled={busy || !finalName || unchanged || Boolean(problem)}>
            {busy ? "Renaming…" : "Rename"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

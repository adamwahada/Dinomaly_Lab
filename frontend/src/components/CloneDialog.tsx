import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { FolderEntry, Project } from "../api/types";
import { Modal } from "./Modal";

/** Make an independent copy of a dataset to experiment on (for example with a colour conversion). The copy is named
 * after the dataset by default (`<name>_v1`, `_v2`, … the first one that is free) and the name can be anything else
 * that is free: it is the folder's name from then on. The original is never changed. */

const NAME_OK = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

/** `<name>_v<n>` for the first n (from 1) that no folder of the list uses (compared without regard to case). */
export function nextCloneName(name: string, existing: string[]): string {
  const taken = new Set(existing.map((other) => other.toLowerCase()));
  for (let n = 1; ; n += 1) {
    const candidate = `${name}_v${n}`;
    if (!taken.has(candidate.toLowerCase())) return candidate;
  }
}

export function CloneDialog({ folder, existing, project, onClose, onDone }: {
  folder: FolderEntry | null;
  /** Names of the folders already in the list (a clone cannot reuse one). */
  existing: string[];
  project: Project;
  onClose: () => void;
  onDone: (message: string) => void | Promise<void>;
}) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const key = folder?.relative;
  useEffect(() => {
    setName(folder ? nextCloneName(folder.name, existing) : ""); setBusy(false); setError("");
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps -- only when another dataset is opened

  const finalName = name.trim();
  const problem = !finalName ? ""
    : !NAME_OK.test(finalName) ? "Use letters, digits, '.', '_' and '-' (up to 64 characters)."
      : existing.some((other) => other.toLowerCase() === finalName.toLowerCase()) ? "A dataset with this name already exists." : "";

  async function submit() {
    if (!folder) return;
    setBusy(true);
    setError("");
    try {
      await api("/api/datasets/clone", { method: "POST", body: { project_id: project.id, source: folder.name, name: finalName } });
      await onDone(`${folder.name} was cloned as ${finalName}.`);
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="clone-dialog" open={Boolean(folder)} onClose={() => { if (!busy) onClose(); }}
      title={`Clone ${folder?.name ?? ""}`} meta={folder ? `${folder.images} image${folder.images === 1 ? "" : "s"}` : ""}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy && finalName && !problem) void submit(); }}>
        <p className="meta">
          Makes an independent copy of {folder?.name}, with its masks and everything else, to experiment on, for example
          with a colour conversion. {folder?.name} is not changed.
        </p>
        <label htmlFor="clone-name">Name of the clone</label>
        <input id="clone-name" type="text" value={name} disabled={busy} autoComplete="off" maxLength={64} data-autofocus
          aria-invalid={Boolean(problem)} onChange={(event) => setName(event.target.value)} />
        {problem && <p className="warn">{problem}</p>}
        {busy && <p className="meta" role="status">Copying… a large dataset can take a minute or two.</p>}
        {error && <p className="warn" id="clone-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="clone-confirm" disabled={busy || !finalName || Boolean(problem)}>
            {busy ? "Cloning…" : "Clone dataset"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

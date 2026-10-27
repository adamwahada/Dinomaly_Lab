import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router";

import { api, errorMessage } from "../api/client";
import type { CheckpointEntry, FolderEntry, Project } from "../api/types";
import { about, useLatest, useLive } from "../app/live";
import { projectPath, scoped } from "../app/project";
import { formatBytes, formatDate } from "../lib/format";
import { checkpointDownloadUrl } from "../lib/checkpointLinks";
import { IconLink } from "./Icons";
import { Modal } from "./Modal";

/** The checkpoints that were trained on one dataset (matched on the dataset's folder name, as the checkpoint list
 * shows it), each one downloadable from here. Archived ones are listed too, marked. */
export function DatasetCheckpoints({ folder, project, onClose }: { folder: FolderEntry | null; project: Project; onClose: () => void }) {
  const [items, setItems] = useState<CheckpointEntry[] | null>(null);
  const [error, setError] = useState("");

  const name = folder?.name;
  const latest = useLatest();
  const load = useCallback(async () => {
    if (!name) return;
    const ticket = latest.take();
    try {
      const payload = await api<{ checkpoints: CheckpointEntry[] }>(scoped("/api/checkpoints", project.id));
      if (latest.isLatest(ticket)) { setItems((payload.checkpoints ?? []).filter((item) => item.dataset_name === name)); setError(""); }
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(errorMessage(failure));
    }
  }, [name, project.id, latest]);
  useEffect(() => { setItems(null); setError(""); void load(); }, [load]);
  useLive((event) => Boolean(name) && about(["checkpoint"], project.id)(event), () => void load());

  return (
    <Modal id="dataset-checkpoints" open={Boolean(folder)} onClose={onClose} title={`Checkpoints trained on ${name ?? ""}`}
      meta={items ? `${items.length} checkpoint${items.length === 1 ? "" : "s"}` : ""}>
      {error ? <p className="warn" role="alert">{error}</p>
        : items === null ? <p className="meta" role="status">Loading…</p>
          : items.length === 0 ? <p className="meta" id="dataset-checkpoints-empty">No checkpoint was trained on this dataset yet.</p> : (
            <div className="table-scroll">
              <table className="data-table" id="dataset-checkpoint-list">
                <thead><tr><th>Checkpoint</th><th>Modified</th><th className="num">Size</th><th /></tr></thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.name}>
                      <td className="cell-wrap">
                        <strong>{item.name}</strong>
                        {item.archived && <> <span className="badge b-neutral">Archived</span></>}
                        {!item.ready && <> <span className="badge b-warn">Saving…</span></>}
                      </td>
                      <td className="muted">{formatDate(item.modified_at) || "–"}</td>
                      <td className="num muted">{formatBytes(item.size_bytes)}</td>
                      <td>
                        <div className="row-actions">
                          {item.ready && <IconLink icon="download" label={`Download ${item.name}`} tip="Download checkpoint"
                            hint="Save the weights file (.pth) to your computer." href={checkpointDownloadUrl(project.id, item.name)} download={item.name} />}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      <div className="actions">
        {name && <Link to={`${projectPath(project.id, "checkpoints")}?dataset=${encodeURIComponent(name)}`} className="button-link secondary"
          id="open-in-checkpoints">Open in Checkpoints</Link>}
        <button type="button" className="secondary" onClick={onClose}>Close</button>
      </div>
    </Modal>
  );
}

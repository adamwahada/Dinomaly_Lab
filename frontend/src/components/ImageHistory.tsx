import { useEffect, useMemo, useState } from "react";

import { errorMessage } from "../api/client";
import type { ImageEventAction, ImageHistory as History, Project } from "../api/types";
import { formatDate } from "../lib/format";
import { loadImageHistory } from "../lib/imageEdit";
import { Modal } from "./Modal";
import { Pager, type Paging } from "./Pager";

const ACTION: Record<ImageEventAction, { label: string; badge: string }> = {
  moved: { label: "Moved", badge: "b-admin" },
  deleted: { label: "Deleted", badge: "b-bad" },
  restored: { label: "Restored", badge: "b-ok" },
  purged: { label: "Wiped", badge: "b-warn" },
};

/** What people did to a dataset's images: who moved or deleted which image, from where to where, newest first. */
export function ImageHistory({ open, dataset, project, refreshKey, onClose }: {
  open: boolean;
  dataset: string | null;
  project: Project;
  /** Changes when the dataset changed, so an open list is read again. */
  refreshKey: unknown;
  onClose: () => void;
}) {
  const [history, setHistory] = useState<History | null>(null);
  const [error, setError] = useState("");
  const [page, setPage] = useState(0);
  const [size, setSize] = useState(25);

  useEffect(() => { if (open) { setPage(0); setHistory(null); setError(""); } }, [open, dataset]);
  useEffect(() => {
    if (!open || !dataset) return;
    const controller = new AbortController();
    loadImageHistory(project, dataset, size, page * size, controller.signal)
      .then((next) => { if (!controller.signal.aborted) { setHistory(next); setError(""); } })
      .catch((failure) => { if (!controller.signal.aborted) setError(errorMessage(failure)); });
    return () => controller.abort();
  }, [open, dataset, project, page, size, refreshKey]);

  const total = history?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
  const paging: Paging = useMemo(() => ({
    total, page: Math.min(page, pages - 1), size, pages,
    setPage: (next) => setPage(next), setSize: (next) => { setSize(next); setPage(0); },
  }), [total, page, size, pages]);

  const where = (from: string | null, to: string | null, category: string | null) => {
    const prefix = category ? `${category} / ` : "";
    // Leaving the dataset goes to its deleted box, and a restore comes out of it.
    return `${from ? `${prefix}${from}` : "Deleted box"} → ${to ? `${prefix}${to}` : "Deleted box"}`;
  };

  return (
    <Modal id="image-history" className="modal history-modal" open={open} onClose={onClose}
      title="Image history" meta={dataset ? `${dataset}${history ? ` · ${total} ${total === 1 ? "event" : "events"}` : ""}` : ""}>
      {error && <p className="warn" role="alert">{error}</p>}
      {!error && !history && <p className="meta" role="status">Loading…</p>}
      {history && history.events.length === 0 && <p className="table-empty" id="history-empty">Nothing has been moved or deleted in this dataset yet.</p>}
      {history && history.events.length > 0 && (
        <>
          <div className="table-scroll">
            <table className="data-table nowrap" id="history-table">
              <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Image</th><th>From → to</th><th>Mask</th></tr></thead>
              <tbody>
                {history.events.map((event) => (
                  <tr key={event.id}>
                    <td>{formatDate(event.at)}</td>
                    <td>{event.user}</td>
                    <td><span className={`badge ${ACTION[event.action]?.badge ?? "b-neutral"}`}>{ACTION[event.action]?.label ?? event.action}</span></td>
                    <td className="cell-wrap">{event.image}</td>
                    <td>{event.action === "purged" ? "wiped from the box" : where(event.from, event.to, event.category)}</td>
                    <td className="muted">{event.mask_note ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager paging={paging} sizes={[25, 50, 100]} />
        </>
      )}
    </Modal>
  );
}

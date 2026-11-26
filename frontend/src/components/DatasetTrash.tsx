import { useCallback, useEffect, useMemo, useState } from "react";

import { errorMessage } from "../api/client";
import { about, useLive } from "../app/live";
import type { Project, TrashEntry, TrashListing } from "../api/types";
import { formatBytes, formatDate } from "../lib/format";
import { loadTrash, plural, purgeTrash, restoreFromTrash } from "../lib/imageEdit";
import { Icon } from "./Icons";
import { Modal } from "./Modal";
import { Pager, usePaging } from "./Pager";
import { useToast } from "./ToastProvider";

interface Wipe { ids: string[] | null; entries: TrashEntry[] }

/** A dataset's deleted box: images (and their masks) taken out of the dataset, kept until somebody wipes them.
 * Anyone who can change the project restores; wiping for good is for administrators. */
export function DatasetTrash({ open, dataset, project, isAdmin, canChange, onClose, onChanged }: {
  open: boolean;
  dataset: string | null;
  project: Project;
  isAdmin: boolean;
  /** False in an archived project: the box can be looked at but not changed. */
  canChange: boolean;
  onClose: () => void;
  /** Something moved in or out of the box: reload the folder shown. */
  onChanged: () => void | Promise<void>;
}) {
  const toast = useToast();
  const [listing, setListing] = useState<TrashListing | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [wipe, setWipe] = useState<Wipe | null>(null);
  const [typed, setTyped] = useState("");
  const [wipeError, setWipeError] = useState("");

  const reload = useCallback(async (signal?: AbortSignal) => {
    if (!dataset) return;
    try {
      const next = await loadTrash(project, dataset, signal);
      if (signal?.aborted) return;
      setListing(next);
      setError("");
      setChosen((now) => new Set([...now].filter((id) => next.entries.some((entry) => entry.id === id))));
    } catch (failure) {
      if (!signal?.aborted) setError(errorMessage(failure));
    }
  }, [dataset, project]);

  useEffect(() => {
    setListing(null); setError(""); setChosen(new Set()); setWipe(null); setTyped(""); setWipeError("");
    if (!open || !dataset) return;
    const controller = new AbortController();
    void reload(controller.signal);
    return () => controller.abort();
  }, [open, dataset, project.id]); // eslint-disable-line react-hooks/exhaustive-deps -- when it opens

  // Someone else changed the project's datasets while the box is open: read it again.
  useLive(about(["dataset"], project.id), () => { if (open && !busy) void reload(); });

  const entries = listing?.entries ?? [];
  const { slice, paging } = usePaging(entries, `${open}|${dataset}`, 24);
  const chosenEntries = useMemo(() => entries.filter((entry) => chosen.has(entry.id)), [entries, chosen]);
  const toggle = (id: string) => setChosen((now) => {
    const next = new Set(now);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  async function restore(ids: string[] | null) {
    if (!dataset) return;
    setBusy(true);
    try {
      const result = await restoreFromTrash(project, dataset, ids ? { ids } : { all: true });
      if (result.restored.length) toast(`${plural(result.restored.length, "image")} restored to the dataset.`);
      if (result.skipped.length) {
        const first = result.skipped.slice(0, 3).map((item) => `${entries.find((entry) => entry.id === item.id)?.name ?? item.id}: ${item.reason}`).join("; ");
        toast(`${plural(result.skipped.length, "image")} not restored. ${first}`, { tone: "warn", timeout: 8000 });
      }
      setChosen(new Set());
      await reload();
      await onChanged();
    } catch (failure) {
      toast(errorMessage(failure), { tone: "warn", timeout: 8000 });
    } finally {
      setBusy(false);
    }
  }

  async function confirmWipe() {
    if (!dataset || !wipe) return;
    setBusy(true);
    setWipeError("");
    try {
      const result = await purgeTrash(project, dataset, wipe.ids ? { ids: wipe.ids } : { all: true });
      toast(`${plural(result.purged, "image")} wiped from the server (${plural(result.files, "file")}, ${formatBytes(result.bytes)}).`);
      setWipe(null);
      setTyped("");
      setChosen(new Set());
      await reload();
      await onChanged();
    } catch (failure) {
      setWipeError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  const wipeFiles = wipe ? wipe.entries.length + wipe.entries.filter((entry) => entry.has_mask).length : 0;
  const wipeBytes = wipe ? wipe.entries.reduce((sum, entry) => sum + entry.bytes, 0) : 0;
  const wholeBox = Boolean(wipe && wipe.ids === null);
  const selection = chosenEntries.length;

  return (
    <>
      <Modal id="dataset-trash" className="modal trash-modal" open={open && !wipe} onClose={() => { if (!busy) onClose(); }}
        title="Deleted box" meta={dataset ? `${dataset} · ${listing ? `${plural(entries.length, "image")} · ${formatBytes(listing.total_bytes)}` : "loading…"}` : ""}>
        {error && <p className="warn" role="alert">{error}</p>}
        {!error && !listing && <p className="meta" role="status">Loading…</p>}
        {listing && entries.length === 0 && <p className="table-empty" id="trash-empty">The deleted box is empty.</p>}
        {listing && entries.length > 0 && (
          <>
            <p className="meta">Images taken out of this dataset wait here with their masks. Restore puts them back where they were; wiping removes them from the server for good.</p>
            <div className="trash-bar">
              <span id="trash-selected">{selection ? `${selection} selected` : "None selected"}</span>
              <button type="button" className="secondary small" disabled={busy || entries.length === 0}
                onClick={() => setChosen(chosen.size === entries.length ? new Set() : new Set(entries.map((entry) => entry.id)))}>
                {chosen.size === entries.length ? "Clear selection" : `Select all ${entries.length}`}
              </button>
              <span className="trash-bar-end">
                {canChange && (
                  <>
                    <button type="button" className="secondary small" id="trash-restore" disabled={busy || selection === 0}
                      onClick={() => void restore(chosenEntries.map((entry) => entry.id))}>Restore selected</button>
                    <button type="button" className="secondary small" id="trash-restore-all" disabled={busy}
                      onClick={() => void restore(null)}>Restore all</button>
                  </>
                )}
                {isAdmin && canChange && (
                  <>
                    <button type="button" className="danger small" id="trash-wipe" disabled={busy || selection === 0}
                      onClick={() => setWipe({ ids: chosenEntries.map((entry) => entry.id), entries: chosenEntries })}>Wipe selected for good</button>
                    <button type="button" className="danger small" id="trash-empty-box" disabled={busy}
                      onClick={() => setWipe({ ids: null, entries })}>Empty box</button>
                  </>
                )}
              </span>
            </div>
            <div className="image-grid trash-grid" id="trash-grid">
              {slice.map((entry) => {
                const picked = chosen.has(entry.id);
                return (
                  <button key={entry.id} type="button" role="checkbox" aria-checked={picked}
                    className={`selectable${picked ? " selected" : ""}`} onClick={() => toggle(entry.id)}>
                    <img src={entry.preview} alt={entry.name} loading="lazy" />
                    <i className="tile-check" aria-hidden="true">{picked && <Icon name="check" size={14} className="" />}</i>
                    <span className="trash-name">{entry.name}</span>
                    <span className="trash-meta">from {entry.category ? `${entry.category} / ` : ""}{entry.from}{entry.has_mask ? " · with mask" : ""}</span>
                    <span className="trash-meta">{entry.trashed_by} · {formatDate(entry.trashed_at)} · {formatBytes(entry.bytes)}</span>
                  </button>
                );
              })}
            </div>
            <Pager paging={paging} sizes={[24, 48, 96]} />
          </>
        )}
      </Modal>

      <Modal id="trash-wipe-dialog" className="modal modal-danger" open={open && Boolean(wipe)}
        onClose={() => { if (!busy) { setWipe(null); setTyped(""); setWipeError(""); } }}
        title={wholeBox ? "Empty the deleted box for good?" : `Wipe ${plural(wipe?.entries.length ?? 0, "image")} for good?`} meta={dataset ?? ""}>
        <form onSubmit={(event) => { event.preventDefault(); if (!busy && (!wholeBox || typed.trim().toLowerCase() === "wipe")) void confirmWipe(); }}>
          <p>
            <strong>{plural(wipe?.entries.length ?? 0, "image")}</strong> and {plural(wipeFiles - (wipe?.entries.length ?? 0), "mask")}
            {" "}({plural(wipeFiles, "file")}, {formatBytes(wipeBytes)}) will be removed from the server for good. This cannot be undone.
          </p>
          <p className="warn">Their history stays, but the files cannot be restored afterwards.</p>
          {wholeBox && (
            <div>
              <label htmlFor="wipe-confirm">Type <strong>wipe</strong> to confirm</label>
              <input id="wipe-confirm" type="text" value={typed} autoComplete="off" data-autofocus onChange={(event) => setTyped(event.target.value)} />
            </div>
          )}
          {wipeError && <p className="warn" role="alert">{wipeError}</p>}
          <div className="actions">
            <button type="button" className="secondary" data-autofocus={wholeBox ? undefined : true} disabled={busy}
              onClick={() => { setWipe(null); setTyped(""); setWipeError(""); }}>Cancel</button>
            <button type="submit" id="wipe-confirm-button" className="danger"
              disabled={busy || (wholeBox && typed.trim().toLowerCase() !== "wipe")}>{busy ? "Wiping…" : "Wipe for good"}</button>
          </div>
        </form>
      </Modal>
    </>
  );
}

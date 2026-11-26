import { useEffect, useState } from "react";

import { errorMessage } from "../api/client";
import type { ImageEdit, Project } from "../api/types";
import { deleteImages, plural, skippedText } from "../lib/imageEdit";
import type { EditItem } from "./ImageMoveDialog";
import { Modal } from "./Modal";

/** The red question before images go to the dataset's deleted box. They are not wiped: the box keeps them until
 * somebody empties it, and they can be restored from there. */
export function ImageDeleteDialog({ items, edit, project, onClose, onDone }: {
  /** The images to delete (null: closed). */
  items: EditItem[] | null;
  edit: ImageEdit | null;
  project: Project;
  onClose: () => void;
  onDone: (message: string, warning: string) => void | Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const open = Boolean(items && edit);
  useEffect(() => { setBusy(false); setError(""); }, [open, items?.length]);

  if (!items || !edit) return <Modal id="image-delete-dialog" open={false} onClose={onClose} title="Delete images">{null}</Modal>;
  const count = items.length;
  const nameOf = (relative: string) => items.find((item) => item.relative === relative)?.name ?? relative;

  async function submit() {
    if (!items || !edit) return;
    setBusy(true);
    setError("");
    try {
      const result = await deleteImages(project, edit.dataset, items.map((item) => item.relative));
      if (result.trashed.length === 0) {
        setError(result.skipped.length ? skippedText(result.skipped, nameOf) : "Nothing was deleted.");
        return;
      }
      await onDone(`${plural(result.trashed.length, "image")} moved to the deleted box. Open the deleted box to restore ${result.trashed.length === 1 ? "it" : "them"}.`,
        result.skipped.length ? skippedText(result.skipped, nameOf) : "");
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="image-delete-dialog" className="modal modal-danger" open onClose={() => { if (!busy) onClose(); }}
      title={`Move ${plural(count, "image")} to the deleted box?`}
      meta={`${edit.category ? `${edit.category} / ` : ""}${edit.group} in ${edit.dataset}`}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy) void submit(); }}>
        <p>
          {count === 1 ? <strong>{items[0].name}</strong> : <strong>{plural(count, "image")}</strong>} will leave the dataset
          {" "}and wait in its deleted box, together with {count === 1 ? "its" : "their"} ground-truth mask if {count === 1 ? "it has" : "they have"} one.
          Nothing is wiped from the server until the box is emptied, and what is in the box can be restored.
        </p>
        <p className="meta">Checkpoints already trained on this dataset keep their results but no longer match its content.</p>
        {count > 1 && (
          <ul className="meta delete-names">
            {items.slice(0, 6).map((item) => <li key={item.relative}>{item.name}</li>)}
            {count > 6 && <li>… and {count - 6} more</li>}
          </ul>
        )}
        {busy && <p className="meta" role="status">Moving to the deleted box…</p>}
        {error && <p className="warn" id="delete-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="secondary" data-autofocus disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="delete-confirm" className="danger" disabled={busy}>
            {busy ? "Moving…" : "Move to the deleted box"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

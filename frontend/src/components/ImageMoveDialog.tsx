import { useEffect, useState } from "react";

import { errorMessage } from "../api/client";
import type { ImageEdit, ImageGroup, MoveResult, Project } from "../api/types";
import { GROUP_INFO, moveImages, plural, skippedText } from "../lib/imageEdit";
import { Modal } from "./Modal";

/** An image the dialogs act on: the path under the datasets folder and its file name. */
export interface EditItem { relative: string; name: string }

/** Choose where the images go inside the same dataset. Nothing leaves the dataset: they only change group. */
export function ImageMoveDialog({ items, edit, project, onClose, onDone }: {
  /** The images to move (null: closed). */
  items: EditItem[] | null;
  edit: ImageEdit | null;
  project: Project;
  onClose: () => void;
  /** Called after at least one image moved; `warning` lists the ones left where they were. */
  onDone: (message: string, warning: string) => void | Promise<void>;
}) {
  const [target, setTarget] = useState<ImageGroup | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const open = Boolean(items && edit);
  useEffect(() => { setTarget(""); setBusy(false); setError(""); }, [open, items?.length, edit?.group]);

  if (!items || !edit) return <Modal id="image-move-dialog" open={false} onClose={onClose} title="Move images">{null}</Modal>;
  const count = items.length;
  const nameOf = (relative: string) => items.find((item) => item.relative === relative)?.name ?? relative;
  const toGood = target === "train/good" || target === "test/good";

  async function submit() {
    if (!items || !edit || !target) return;
    setBusy(true);
    setError("");
    try {
      const result: MoveResult = await moveImages(project, edit.dataset, items.map((item) => item.relative), target);
      if (result.moved.length === 0) {
        setError(result.skipped.length ? skippedText(result.skipped, nameOf) : "Nothing was moved.");
        return;
      }
      const removed = result.moved.filter((item) => item.mask === "removed").length;
      const note = removed ? ` ${plural(removed, "mask")} went to the deleted box.` : "";
      await onDone(`Moved ${plural(result.moved.length, "image")} to ${target}.${note}`,
        result.skipped.length ? skippedText(result.skipped, nameOf) : "");
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="image-move-dialog" open onClose={() => { if (!busy) onClose(); }} title="Move images"
      meta={`${plural(count, "image")} from ${edit.category ? `${edit.category} / ` : ""}${edit.group} in ${edit.dataset}`}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy && target) void submit(); }}>
        <p className="meta">Move to another group of this dataset. Checkpoints already trained on it keep their results but no longer match its content.</p>
        <fieldset className="move-targets" disabled={busy}>
          <legend className="visually-hidden">Move to</legend>
          {edit.targets.map((group) => (
            <label key={group} className={`move-target${target === group ? " chosen" : ""}`}>
              <input type="radio" name="move-target" value={group} checked={target === group}
                onChange={() => setTarget(group)} data-autofocus={group === edit.targets[0] ? true : undefined} />
              <span><strong>{GROUP_INFO[group].title}</strong><span className="hint">{GROUP_INFO[group].text}</span></span>
            </label>
          ))}
        </fieldset>
        {edit.group === "test/bad" && toGood && (
          <p className="warn" id="move-mask-warning">Their masks, if they have one, are no longer valid for a normal image: they go to the deleted box with the image's history.</p>
        )}
        {target === "test/bad" && (
          <p className="warn" id="move-nomask-warning">These images will have no mask. Pixel metrics need a mask for every test/bad image, so add masks or expect image-level metrics only.</p>
        )}
        {busy && <p className="meta" role="status">Moving…</p>}
        {error && <p className="warn" id="move-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="move-confirm" disabled={busy || !target}>
            {busy ? "Moving…" : target ? `Move ${plural(count, "image")} to ${target}` : "Choose a group"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

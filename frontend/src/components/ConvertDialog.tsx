import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { ColorMode, FolderEntry, Project } from "../api/types";
import { Modal } from "./Modal";

/** Give a clone's images a colour conversion, in place. Only clones can be converted (the original is the dataset to
 * come back to), and a clone is converted once: to try another mode, clone the original again. */

export const MODE_LABEL: Record<ColorMode, string> = { hsv: "HSV", hs: "HS", hue: "Hue", lab_a: "Lab A" };

const MODES: { mode: ColorMode; title: string; text: string }[] = [
  { mode: "hsv", title: "HSV", text: "Hue, saturation and value, packed into the three channels of each image." },
  { mode: "hs", title: "HS", text: "Hue and saturation only. Brightness is fixed, so reflections lose their intensity." },
  { mode: "hue", title: "Hue", text: "Hue only: each pixel keeps its colour at full saturation and brightness, so shadows and glare disappear." },
  { mode: "lab_a", title: "Lab A", text: "The a* channel of Lab only (green to red). Luminance is dropped." },
];

export function ConvertDialog({ folder, project, onClose, onDone }: {
  folder: FolderEntry | null;
  project: Project;
  onClose: () => void;
  onDone: (message: string) => void | Promise<void>;
}) {
  const [mode, setMode] = useState<ColorMode>("hsv");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const key = folder?.relative;
  useEffect(() => { setMode("hsv"); setBusy(false); setError(""); }, [key]);

  async function submit() {
    if (!folder) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ converted: number }>("/api/datasets/convert", {
        method: "POST", body: { project_id: project.id, name: folder.name, mode },
      });
      await onDone(`${folder.name} was converted to ${MODE_LABEL[mode]}: ${result.converted} image${result.converted === 1 ? "" : "s"}.`);
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="convert-dialog" open={Boolean(folder)} onClose={() => { if (!busy) onClose(); }}
      title={`Convert ${folder?.name ?? ""}`} meta={folder?.clone ? `Clone of ${folder.clone.from}` : ""}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy) void submit(); }}>
        <fieldset className="choices" disabled={busy}>
          <legend>Convert the images to</legend>
          {MODES.map((option) => (
            <label key={option.mode} className={`choice${mode === option.mode ? " selected" : ""}`}>
              <input type="radio" name="convert-mode" value={option.mode} checked={mode === option.mode}
                onChange={() => setMode(option.mode)} data-autofocus={option.mode === "hsv" ? true : undefined} />
              <span><strong>{option.title}</strong><small>{option.text}</small></span>
            </label>
          ))}
        </fieldset>
        <p className="meta">
          The images of {folder?.name} are replaced by the converted ones; masks and other files stay as they are.
          {folder?.clone ? ` ${folder.clone.from} is not changed.` : ""} A clone is converted once: clone the original
          again to try another mode. Train on it with input mode RGB, since the converted channels are already in the files.
        </p>
        {busy && <p className="meta" role="status">Converting… a large dataset can take a few minutes.</p>}
        {error && <p className="warn" id="convert-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="convert-confirm" disabled={busy}>{busy ? "Converting…" : `Convert to ${MODE_LABEL[mode]}`}</button>
        </div>
      </form>
    </Modal>
  );
}

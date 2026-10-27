import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { FolderEntry, Project, SplitResult } from "../api/types";
import { Modal } from "./Modal";

/** Split a dataset that has separate good and anomaly folders into the train/test layout. The result is a
 * new dataset next to the original, or (administrators only) takes the original's place so that only the split
 * version remains. The server checks everything again; the preview here mirrors its rounding. */

const NAME_OK = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

/** Python's round(): halves go to the even number, like the server's split. */
function roundHalfEven(value: number): number {
  const floor = Math.floor(value);
  const rest = value - floor;
  if (rest < 0.5) return floor;
  if (rest > 0.5) return floor + 1;
  return floor % 2 === 0 ? floor : floor + 1;
}

export function trainShare(good: number, percent: number): number {
  if (good <= 1) return good;
  return Math.min(Math.max(roundHalfEven((good * percent) / 100), 1), good - 1);
}

const suggestName = (name: string) => `${name}_split`.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64);

export function SplitDialog({ folder, existing, project, canReplace, onClose, onDone }: {
  folder: FolderEntry | null;
  /** Names of the folders already in the list (a new dataset cannot reuse one). */
  existing: string[];
  project: Project;
  canReplace: boolean;
  onClose: () => void;
  onDone: (message: string) => void | Promise<void>;
}) {
  const [percent, setPercent] = useState("80");
  const [name, setName] = useState("");
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const key = folder?.relative;
  useEffect(() => {
    setPercent("80"); setName(folder ? suggestName(folder.name) : ""); setReplace(false); setBusy(false); setError("");
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps -- only when another dataset is opened

  const share = Number(percent);
  const percentOk = percent.trim() !== "" && Number.isFinite(share) && share >= 1 && share <= 99;
  const finalName = replace ? folder?.name ?? "" : name.trim();
  const nameProblem = replace || !name.trim() ? ""
    : !NAME_OK.test(finalName) ? "Use letters, digits, '.', '_' and '-' (up to 64 characters)."
      : existing.some((other) => other.toLowerCase() === finalName.toLowerCase()) ? "A dataset with this name already exists." : "";
  const good = folder?.source_good ?? 0;
  const bad = folder?.source_bad ?? 0;
  const train = percentOk ? trainShare(good, share) : 0;

  async function submit() {
    if (!folder) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<SplitResult>("/api/split", {
        method: "POST",
        body: { project_id: project.id, source: folder.relative, destination_name: finalName, train_percent: share, seed: 1, replace_original: replace },
      });
      const counts = result.counts;
      const summary = `train ${counts.train_good} good, test ${counts.test_good} good and ${counts.test_bad} anomaly`;
      await onDone(replace ? `${folder.name} was split and replaced: ${summary}.` : `${finalName} is ready: ${summary}.`);
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal id="split-dialog" open={Boolean(folder)} onClose={() => { if (!busy) onClose(); }}
      title={`Split ${folder?.name ?? ""}`} meta={`${good} good · ${bad} anomaly images`}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy && percentOk && !nameProblem && finalName) void submit(); }}>
        <label htmlFor="split-percent">Share of the good images used for training (%)</label>
        <input id="split-percent" type="number" min={1} max={99} value={percent} disabled={busy} data-autofocus
          aria-invalid={!percentOk} onChange={(event) => setPercent(event.target.value)} />
        <p className="meta" id="split-preview">
          {percentOk
            ? `${train} good image${train === 1 ? "" : "s"} go to train, ${good - train} to test. All ${bad} anomaly images go to test.`
            : "Enter a percentage from 1 to 99."}
        </p>

        <label htmlFor="split-name">New dataset name</label>
        <input id="split-name" type="text" value={replace ? folder?.name ?? "" : name} disabled={busy || replace} autoComplete="off" maxLength={64}
          aria-invalid={Boolean(nameProblem)} onChange={(event) => setName(event.target.value)} />
        {nameProblem && <p className="warn">{nameProblem}</p>}

        {canReplace && (
          <>
            <label className="check split-replace">
              <input id="split-replace" type="checkbox" checked={replace} disabled={busy} onChange={(event) => setReplace(event.target.checked)} />
              Replace the original dataset
            </label>
            <p className={replace ? "warn" : "meta"}>
              {replace ? `${folder?.name} is deleted once the split is made and the split dataset takes its name, so only the split version remains.`
                : `Keep ${folder?.name} as it is and add the split version next to it.`}
            </p>
          </>
        )}
        {error && <p className="warn" id="split-error" role="alert">{error}</p>}

        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="split-confirm" disabled={busy || !percentOk || Boolean(nameProblem) || !finalName}>
            {busy ? "Splitting…" : replace ? "Split and replace" : "Split dataset"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

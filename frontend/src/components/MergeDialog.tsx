import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { Project } from "../api/types";
import { Modal } from "./Modal";

/** Merge the chosen datasets into a new one. The ones with the same structure are merged; the others are left out and
 * the reason is shown first (a preview that changes nothing), so what will happen is clear before it is done. */

interface Plan {
  kind: string;
  categories: string[];
  color_mode: string | null;
  masks: string;
  merged: { name: string; counts: Record<string, number> }[];
  not_merged: { name: string; reason: string }[];
  counts: { train_good: number; test_good: number; test_bad: number; masks: number };
}

interface MergeResult { merged: boolean; plan?: Plan; name?: string; files_renamed?: number }

const NAME_OK = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

export function MergeDialog({ names, existing, project, onClose, onDone }: {
  /** The datasets chosen (null: closed). */
  names: string[] | null;
  existing: string[];
  project: Project;
  onClose: () => void;
  onDone: (message: string) => void | Promise<void>;
}) {
  const [name, setName] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const key = names?.join("|") ?? "";
  useEffect(() => {
    setName(""); setPlan(null); setBusy(false); setError("");
    if (!names) return;
    let cancelled = false;
    api<MergeResult>("/api/datasets/merge", { method: "POST", body: { project_id: project.id, sources: names, dry_run: true } })
      .then((result) => { if (!cancelled) setPlan(result.plan ?? null); })
      .catch((failure) => { if (!cancelled) setError(errorMessage(failure)); });
    return () => { cancelled = true; };
  }, [key, project.id]); // eslint-disable-line react-hooks/exhaustive-deps -- when another selection is opened

  const finalName = name.trim();
  const problem = !finalName ? ""
    : !NAME_OK.test(finalName) ? "Use letters, digits, '.', '_' and '-' (up to 64 characters)."
      : existing.some((other) => other.toLowerCase() === finalName.toLowerCase()) ? "A dataset with this name already exists." : "";

  async function submit() {
    if (!names) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<MergeResult & { merged: boolean }>("/api/datasets/merge",
        { method: "POST", body: { project_id: project.id, sources: names, name: finalName } });
      const left = (plan?.not_merged.length ?? 0) ? ` ${plan?.not_merged.length} not merged.` : "";
      await onDone(`${finalName} was made from ${plan?.merged.length ?? result.plan?.merged.length ?? "the"} datasets.${left}`);
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  const description = plan ? [
    plan.kind === "multi" ? `multi-class (${plan.categories.join(", ")})` : "single dataset",
    plan.color_mode ? plan.color_mode.toUpperCase() : "RGB",
    plan.masks === "all" ? "with masks" : plan.masks === "none" ? "without masks" : "masks for some anomalies",
  ].join(" · ") : "";

  return (
    <Modal id="merge-dialog" open={Boolean(names)} onClose={() => { if (!busy) onClose(); }} title="Merge datasets"
      meta={names ? `${names.length} chosen` : ""}>
      <form onSubmit={(event) => { event.preventDefault(); if (!busy && plan && finalName && !problem) void submit(); }}>
        {!plan && !error && <p className="meta" role="status">Checking the structure of the datasets…</p>}
        {plan && (
          <>
            <p className="meta">
              Datasets with the same structure are merged into a new dataset; the originals are not changed. Files with the same
              name in two datasets are kept, the later one as <em>dataset__name</em>.
            </p>
            <p><strong>Will be merged</strong> ({description}):</p>
            <ul id="merge-plan-merged">
              {plan.merged.map((item) => (
                <li key={item.name}>{item.name} <span className="meta">· train {item.counts.train_good} · test {item.counts.test_good} good, {item.counts.test_bad} anomaly</span></li>
              ))}
            </ul>
            <p className="meta">Result: train {plan.counts.train_good} · test {plan.counts.test_good} good, {plan.counts.test_bad} anomaly · masks {plan.counts.masks}</p>
            {plan.not_merged.length > 0 && (
              <>
                <p className="warn"><strong>Will not be merged</strong> (a different structure):</p>
                <ul id="merge-plan-skipped" className="warn">
                  {plan.not_merged.map((item) => <li key={item.name}>{item.name}: {item.reason}</li>)}
                </ul>
              </>
            )}
            <label htmlFor="merge-name">Name of the new dataset</label>
            <input id="merge-name" type="text" value={name} disabled={busy} autoComplete="off" maxLength={64} data-autofocus
              aria-invalid={Boolean(problem)} onChange={(event) => setName(event.target.value)} />
            {problem && <p className="warn">{problem}</p>}
          </>
        )}
        {busy && <p className="meta" role="status">Merging… a large dataset can take a minute or two.</p>}
        {error && <p className="warn" id="merge-error" role="alert">{error}</p>}
        <div className="actions">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>Cancel</button>
          <button type="submit" id="merge-confirm" disabled={busy || !plan || !finalName || Boolean(problem)}>
            {busy ? "Merging…" : "Merge datasets"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

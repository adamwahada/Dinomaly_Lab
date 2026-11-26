import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";

import { api, errorMessage } from "../api/client";
import type { EvaluationJob, Project, ReadyDataset, VisualizationMode, VisualizationSummary } from "../api/types";
import { useAuth } from "../app/auth";
import { about, useLive } from "../app/live";
import { projectPath } from "../app/project";
import { formatDate, formatNumber } from "../lib/format";
import { useConfirm } from "./ConfirmDialog";
import { IconButton } from "./Icons";
import { PostprocessFields, usePostprocess } from "./PostprocessFields";
import { useToast } from "./ToastProvider";

/** Pictures of a checkpoint's test images: the heatmap of where it sees an anomaly, or a red box around the hottest
 * zone of every image it classifies as anomalous. The job takes the evaluation's place on the GPU (one at a time);
 * the finished ones are listed here and open on their own page. */

const MODE_LABEL: Record<VisualizationMode, string> = { heatmap: "Heatmap", boxes: "Red bounding boxes" };
const ACTIVE = ["starting", "running", "stopping"];

export function VisualizePanel({ name, project, ready, readyError, defaultDataset, readiness, job, canStart, onJob }: {
  name: string;
  project: Project;
  ready: ReadyDataset[] | null;
  readyError: string;
  defaultDataset: string;
  readiness: { ready: boolean; reason: string } | null;
  /** The job on the GPU slot (an evaluation or a visualisation, whoever started it). */
  job: EvaluationJob | null;
  canStart: boolean;
  onJob: (job: EvaluationJob) => void;
}) {
  const { user } = useAuth();
  const toast = useToast();
  const confirm = useConfirm();
  const [dataset, setDataset] = useState(defaultDataset);
  const [mode, setMode] = useState<VisualizationMode>("heatmap");
  const [threshold, setThreshold] = useState("");
  const [categoryThresholds, setCategoryThresholds] = useState<Record<string, string>>({});
  const [limit, setLimit] = useState("");
  const post = usePostprocess(project.id);   // the same optional post-processing as the evaluation
  const [runs, setRuns] = useState<VisualizationSummary[] | null>(null);
  const [runsError, setRunsError] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const navigate = useNavigate();
  const openRun = (run: VisualizationSummary) => navigate(projectPath(project.id, `checkpoints/${encodeURIComponent(name)}/visualizations/${run.run}`));

  // A multi-class dataset has a threshold per category (one category can do better than another): one field each.
  const categories = (ready?.find((item) => item.path === dataset)?.categories ?? []).map((item) => item.name);
  useEffect(() => { setCategoryThresholds({}); }, [dataset]);
  const invalidNumber = (value: string) => value.trim() !== "" && !(Number(value) > 0);

  useEffect(() => {
    setDataset((current) => (current && ready?.some((item) => item.path === current) ? current : defaultDataset));
  }, [defaultDataset, ready]);

  const loadRuns = useCallback(async () => {
    try {
      setRuns((await api<{ visualizations: VisualizationSummary[] }>(
        `/api/visualizations?project_id=${project.id}&checkpoint=${encodeURIComponent(name)}`)).visualizations);
      setRunsError("");
    } catch (failure) {
      setRunsError(errorMessage(failure));
    }
  }, [name, project.id]);
  useEffect(() => { void loadRuns(); }, [loadRuns]);
  useLive(about(["evaluation", "checkpoint"], project.id), () => void loadRuns());
  // A visualisation of this checkpoint just finished: its run is in the list.
  const finished = job?.kind === "visualization" && job.checkpoint_name === name ? job.finished_at : null;
  useEffect(() => { if (finished) void loadRuns(); }, [finished, loadRuns]);

  const active = Boolean(job && ACTIVE.includes(job.status));
  const mine = Boolean(job && job.kind === "visualization" && job.checkpoint_name === name && job.project?.id === project.id);
  const busyWith = active && !mine ? `${job?.kind === "visualization" ? "A visualization" : "An evaluation"} is already running for ${job?.checkpoint_name}.` : "";
  const wait = readiness && !readiness.ready ? readiness.reason : "";
  const badThreshold = categories.length ? categories.some((item) => invalidNumber(categoryThresholds[item] ?? "")) : invalidNumber(threshold);
  const badLimit = limit.trim() !== "" && !(Number.isInteger(Number(limit)) && Number(limit) >= 1);
  const blocked = !canStart || submitting || active || !dataset || badThreshold || badLimit || post.zonesMissing || Boolean(wait) || !readiness;
  const title = !canStart ? "This project is archived." : busyWith || wait || (!dataset ? "Choose a ready dataset."
    : post.zonesMissing ? "Choose the YOLO model that finds the zones, at least one class to keep and how many of its boxes count (1 to 20)." : "Draw this checkpoint's test images");

  async function start(event: FormEvent) {
    event.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const payload = await api<{ job: EvaluationJob }>("/api/visualize", {
        method: "POST", body: {
          project_id: project.id, checkpoint: name, dataset_path: dataset, mode,
          threshold: !categories.length && threshold.trim() !== "" ? Number(threshold) : null,
          thresholds: categories.length ? Object.fromEntries(categories.filter((item) => (categoryThresholds[item] ?? "").trim() !== "")
            .map((item) => [item, Number(categoryThresholds[item])])) : undefined,
          limit: limit.trim() === "" ? null : Number(limit),
          postprocess: post.options(),
        },
      });
      onJob(payload.job);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setSubmitting(false);
    }
  }

  async function stop() {
    if (!await confirm({ title: "Stop visualization", message: "Stop drawing the images? What was drawn so far is not kept.",
      confirmLabel: "Stop", danger: true })) return;
    try {
      onJob((await api<{ job: EvaluationJob }>("/api/evaluation/stop", { method: "POST" })).job);
    } catch (failure) {
      setError(errorMessage(failure));
    }
  }

  async function remove(run: VisualizationSummary) {
    if (!await confirm({ title: `Delete ${run.run}?`, message: "Its pictures and records are removed from the server. This cannot be undone.",
      confirmLabel: "Delete", danger: true })) return;
    try {
      await api(`/api/projects/${project.id}/checkpoints/${encodeURIComponent(name)}/visualizations/${run.run}`, { method: "DELETE" });
      toast(`${run.run} deleted`);
      await loadRuns();
    } catch (failure) {
      setError(errorMessage(failure));
    }
  }

  const status = !mine || !job ? "" : job.status === "failed" ? job.error || "The visualization failed."
    : job.status === "stopped" ? job.error || "The visualization was stopped."
      : job.status === "finished" ? "Finished. It is in the list below."
        : job.status === "stopping" ? "Stopping…" : job.status === "starting" ? "Starting…" : "Drawing the images…";

  return (
    <section className="card" aria-labelledby="visualize-heading">
      <h2 id="visualize-heading">Visualization</h2>
      <form id="visualize-form" onSubmit={start}>
        <label htmlFor="viz-dataset">Dataset (its test images are drawn)</label>
        <select id="viz-dataset" required value={dataset} disabled={active} onChange={(event) => setDataset(event.target.value)}>
          {(ready ?? []).map((item) => (
            <option key={item.path} value={item.path}>{item.relative} · test/good {item.test_good}, test/bad {item.test_bad}</option>
          ))}
        </select>
        <fieldset className="viz-modes" disabled={active}>
          <legend>What to draw</legend>
          {(["heatmap", "boxes"] as const).map((value) => (
            <label className="check" key={value}>
              <input type="radio" name="viz-mode" value={value} checked={mode === value} onChange={() => setMode(value)} />
              {MODE_LABEL[value]}
            </label>
          ))}
          <p className="meta" id="viz-mode-note">
            {mode === "heatmap"
              ? "The anomaly map over the whole photo: the redder, the more anomalous. Drawn on every image."
              : "A red box around the reddest zone that is big enough, on the images the model classifies as anomalous."}
          </p>
        </fieldset>
        <PostprocessFields state={post} idPrefix="viz-" disabled={active} note={(zones, green) => zones || green
          ? `${zones ? "YOLO looks for the zones on the whole card; " : ""}the map is gated as in the evaluation (${
            zones ? "set to 0 outside the best zone of each kept class" : ""}${zones && green ? " and " : ""}${
            green ? "set to 0 on the green board" : ""}) before the image is scored. The threshold is then chosen over the scores of the gated maps, `
            + "and the heat and the boxes are drawn only where the map was kept. For plain RGB datasets."
          : "None: the whole map counts, as the checkpoint was trained and evaluated."} />
        <div className="viz-fields">
          {categories.length === 0 && (
            <label htmlFor="viz-threshold">Threshold <span className="meta">(empty: the best one for this dataset)</span>
              <input id="viz-threshold" type="number" min={0} step="any" value={threshold} disabled={active} placeholder="best"
                aria-invalid={invalidNumber(threshold)} onChange={(event) => setThreshold(event.target.value)} />
            </label>
          )}
          <label htmlFor="viz-limit">Number of images <span className="meta">(empty: all)</span>
            <input id="viz-limit" type="number" min={1} step={1} value={limit} disabled={active} placeholder="all"
              aria-invalid={badLimit} onChange={(event) => setLimit(event.target.value)} />
          </label>
        </div>
        {categories.length > 0 && (
          <fieldset className="viz-thresholds" id="viz-thresholds" disabled={active}>
            <legend>Threshold per class <span className="meta">(empty: the best one for that class)</span></legend>
            <div className="viz-fields">
              {categories.map((item) => (
                <label key={item} htmlFor={`viz-threshold-${item}`}>{item}
                  <input id={`viz-threshold-${item}`} type="number" min={0} step="any" placeholder="best" value={categoryThresholds[item] ?? ""}
                    aria-invalid={invalidNumber(categoryThresholds[item] ?? "")}
                    onChange={(event) => setCategoryThresholds((now) => ({ ...now, [item]: event.target.value }))} />
                </label>
              ))}
            </div>
          </fieldset>
        )}
        {(readyError || (ready && !ready.length)) && (
          <p className="meta">{readyError || <>No ready dataset in this project yet. Split one on the <Link to={projectPath(project.id, "datasets")}>Datasets</Link> page.</>}</p>
        )}
        <p className="warn" id="viz-error" role="alert">{error}</p>
        <div className="actions">
          <button id="start-viz" type="submit" disabled={blocked} title={title}>Visualize</button>
          {active && mine && <button className="secondary" id="stop-viz" type="button" onClick={stop}>Stop</button>}
        </div>
        {!active && (busyWith || wait) && <p className="warn" id="viz-wait">{busyWith || wait}</p>}
      </form>
      <div id="viz-status" className="note">{status}</div>

      <h3>Saved visualizations</h3>
      {runsError ? <p className="warn" role="alert">{runsError}</p>
        : runs === null ? <p className="meta">Loading…</p>
          : runs.length === 0 ? <p className="meta" id="viz-none">None yet for this checkpoint.</p> : (
            <div className="table-scroll">
              <table className="data-table" id="viz-runs">
                <thead><tr><th>Run</th><th>Draws</th><th>Dataset</th><th>Threshold</th><th>Images</th><th>Result</th><th>Made</th><th /></tr></thead>
                <tbody>
                  {runs.map((run) => {
                    const matrix = run.matrix?.all;
                    const missed = matrix ? matrix.fn : run.counts.missed_bad;
                    const alarms = matrix ? matrix.fp : run.counts.false_alarm;
                    return (
                      <tr key={run.run} className="clickable" onClick={() => openRun(run)}>
                        <td><button type="button" className="name-cell" onClick={() => openRun(run)}>{run.run}</button></td>
                        <td>{MODE_LABEL[run.mode]}{run.postprocess?.label && <div className="meta" title={run.postprocess.label}>post-processed</div>}</td>
                        <td className="cell-wrap">{run.dataset}</td>
                        <td className="muted" title={run.threshold_source}>
                          {run.threshold !== null && run.threshold !== undefined ? formatNumber(run.threshold, 5)
                            : (run.thresholds ?? []).map((item) => `${item.category} ${formatNumber(item.value, 5)}`).join(" · ")}
                        </td>
                        <td className="muted">{run.rendered}{run.rendered < run.samples ? ` of ${run.samples}` : ""}</td>
                        <td className="muted">{missed + alarms === 0 ? "all correct" : `${missed} missed, ${alarms} false alarms`}</td>
                        <td className="muted">{formatDate(run.created_at_utc ?? "") || "–"}</td>
                        <td onClick={(event) => event.stopPropagation()}>
                          <div className="row-actions">
                            {user?.isAdmin && (
                              <IconButton icon="trash" danger label={`Delete ${run.run}`} tip="Delete visualization"
                                hint="Remove its pictures and records from the server." onClick={() => void remove(run)} />
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
    </section>
  );
}

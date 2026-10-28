import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { api, errorMessage } from "../api/client";
import type {
  CheckpointDetail, CheckpointEntry, EvaluationJob, EvaluationStatus, GpuReport, ReadyDataset, SavedEvaluation,
} from "../api/types";
import { useAuth } from "../app/auth";
import { about, useLatest, useLive } from "../app/live";
import { ArchivedNotice, projectPath, scoped, useProject } from "../app/project";
import { Icon, IconButton, IconLink } from "../components/Icons";
import { usePaging } from "../components/Pager";
import { TableCard } from "../components/TableCard";
import { useConfirm } from "../components/ConfirmDialog";
import { GpuSummary } from "../components/GpuSummary";
import { Modal } from "../components/Modal";
import { PageHeader } from "../components/PageHeader";
import { RenameDialog, type RenameTarget } from "../components/RenameDialog";
import { VisualizePanel } from "../components/VisualizePanel";
import { useToast } from "../components/ToastProvider";
import { checkpointDownloadUrl } from "../lib/checkpointLinks";
import { formatBytes, formatDate, formatNumber } from "../lib/format";
import { useAssetDelete } from "../lib/useAssetDelete";
import { usePolling } from "../lib/usePolling";

const TRAINING_LABELS: [string, string][] = [
  ["backbone", "Backbone"], ["lc", "Layer grouping"], ["input_mode", "Input mode"], ["total_iters", "Iterations"],
  ["batch_size", "Batch size"], ["image_size", "Image size"], ["crop_size", "Crop size"], ["dropout", "Dropout"],
  ["loose_ratio", "Loose ratio"], ["seed", "Seed"], ["workers", "Workers"], ["final_loss", "Final loss"],
  ["created_at_utc", "Started"], ["completed_at_utc", "Finished"], ["experiment_dir", "Experiment"],
];
const METRIC_LABELS: [string, string][] = [
  ["Sample_AUROC", "Image AUROC"], ["Sample_AP", "Image AP"], ["Sample_F1", "Image F1"], ["Pixel_AUROC", "Pixel AUROC"],
  ["Pixel_AP", "Pixel AP"], ["Pixel_F1", "Pixel F1"], ["Pixel_AUPRO", "Pixel AUPRO"],
  ["Optimal_Threshold_F1", "Best F1 threshold"],
];
const EVAL_LABELS: Record<string, string> = {
  running: "Evaluation is running.", starting: "Evaluation is starting.", stopping: "Stopping evaluation.",
  finished: "Evaluation finished. The metrics are above.",
};
const ACTIVE = ["starting", "running", "stopping"];

const isActive = (job: EvaluationJob | null) => Boolean(job && ACTIVE.includes(job.status));
const day = (value: string) => String(value || "").match(/^(\d{4}-\d{2}-\d{2})/)?.[1] ?? "";
const words = (text: string) => text.toLowerCase().replace(/[_\-./]+/g, " ");

export function matchesQuery(checkpoint: CheckpointEntry, query: string): boolean {
  const tokens = words(query).split(/\s+/).filter(Boolean);
  const when = day(checkpoint.modified_at);
  const haystack = words([checkpoint.name, checkpoint.backbone, checkpoint.dataset_name, when ? formatDate(when) : ""]
    .filter(Boolean).join(" "));
  return tokens.every((token) => haystack.includes(token));
}

export function matchesDate(checkpoint: CheckpointEntry, from: string, to: string): boolean {
  if (!from && !to) return true;
  const when = day(checkpoint.modified_at);
  return Boolean(when) && !(from && when < from) && !(to && when > to);
}

type StatusFilter = "active" | "archived" | "all";

interface YoloModel { name: string; size_bytes: number; classes: string[] | null }
const NO_DATASET = "__none__";

export function CheckpointsPage() {
  const project = useProject();
  const toast = useToast();
  const [params] = useSearchParams();
  const [checkpoints, setCheckpoints] = useState<CheckpointEntry[] | null>(null);
  const [listError, setListError] = useState("");
  const [query, setQuery] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  // "Open in Checkpoints" from a dataset arrives with ?dataset=<name>.
  const [dataset, setDataset] = useState(() => params.get("dataset") || "all");
  const [status, setStatus] = useState<StatusFilter>("active");
  const [newestFirst, setNewestFirst] = useState(false);   // like the Datasets page: off = by name, on = the latest saved first
  const [openName, setOpenName] = useState("");
  const [renaming, setRenaming] = useState<RenameTarget | null>(null);
  const [showFilters, setShowFilters] = useState(() => Boolean(params.get("dataset")));

  const latest = useLatest();
  const loadList = useCallback(async () => {
    const ticket = latest.take();
    try {
      const payload = await api<{ checkpoint_root: string; checkpoints: CheckpointEntry[] }>(scoped("/api/checkpoints", project.id));
      if (latest.isLatest(ticket)) { setCheckpoints(payload.checkpoints || []); setListError(""); }
    } catch (error) {
      if (latest.isLatest(ticket)) setListError(errorMessage(error));
    }
  }, [project.id, latest]);
  useEffect(() => { void loadList(); }, [loadList]);
  // New, saved, archived or removed checkpoints (from anyone): reload the list; filters and the open one stay.
  // An evaluation or a visualisation finishing changes what the list shows for its checkpoint.
  useLive(about(["checkpoint", "evaluation"], project.id), () => void loadList());
  const remove = useAssetDelete(project, async () => { setOpenName(""); await loadList(); });

  async function setArchived(checkpoint: CheckpointEntry, archived: boolean) {
    try {
      await api(`/api/checkpoints/${archived ? "archive" : "unarchive"}`, { method: "POST", body: { project_id: project.id, name: checkpoint.name } });
      toast(archived ? `${checkpoint.name} archived` : `${checkpoint.name} restored`);
      await loadList();
    } catch (failure) {
      toast(errorMessage(failure), { tone: "warn" });
    }
  }

  const all = checkpoints ?? [];
  const datasetOptions = useMemo(() => {
    const counts = new Map<string, number>();
    let unknown = 0;
    for (const item of all) {
      if (item.dataset_name) counts.set(item.dataset_name, (counts.get(item.dataset_name) ?? 0) + 1);
      else unknown += 1;
    }
    return { named: [...counts.entries()].sort((a, b) => a[0].localeCompare(b[0], undefined, { sensitivity: "base" })), unknown };
  }, [all]);
  const archivedCount = all.filter((item) => item.archived).length;

  const filtering = Boolean(query.trim() || from || to || dataset !== "all" || status !== "active");
  const badRange = Boolean(from && to && from > to);
  const visible = useMemo(() => {
    const matching = badRange ? [] : all.filter((checkpoint) =>
      (status === "all" || checkpoint.archived === (status === "archived"))
      && (dataset === "all" || (dataset === NO_DATASET ? !checkpoint.dataset_name : checkpoint.dataset_name === dataset))
      && matchesQuery(checkpoint, query.trim()) && matchesDate(checkpoint, from, to));
    return [...matching].sort(newestFirst
      ? (a, b) => (b.modified_at || "").localeCompare(a.modified_at || "") || a.name.localeCompare(b.name)
      : (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
  }, [all, query, from, to, dataset, status, badRange, newestFirst]);
  const { slice: rows, paging } = usePaging(visible, `${query}|${from}|${to}|${dataset}|${status}|${newestFirst}`);
  const emptyText = filtering ? "No checkpoint matches these filters."
    : archivedCount > 0 ? "Every checkpoint of this project is archived. Choose Archived or All in the filters to see them."
      : "This project has no checkpoint yet.";

  return (
    <>
      <PageHeader title="Checkpoints" />
      <main>
        <ArchivedNotice project={project} />
        <TableCard id="list-view" search={query} onSearch={setQuery} searchLabel="Search checkpoints"
          searchPlaceholder="Name, dataset or backbone" paging={paging}
          actions={(
            <>
              <button type="button" className="icon-act" aria-label="Newest first" id="checkpoint-sort-toggle"
                data-tip={newestFirst ? "Newest first: on" : "Newest first"} data-tip-hint="Put the most recently saved checkpoints at the top."
                aria-pressed={newestFirst} onClick={() => setNewestFirst(!newestFirst)}>
                <Icon name="sort" size={17} className="" />
              </button>
              <button type="button" className="icon-act" id="checkpoint-filter-toggle" aria-label="Filter checkpoints" data-tip="Filter"
                data-tip-hint="Narrow the list by dataset, status or date." aria-pressed={showFilters || dataset !== "all" || status !== "active" || Boolean(from || to)}
                onClick={() => setShowFilters(!showFilters)}><Icon name="filter" size={17} className="" /></button>
            </>
          )}
          filters={showFilters || from || to || dataset !== "all" || status !== "active" ? (
            <>
              <div>
                <label htmlFor="checkpoint-dataset">Dataset</label>
                <select id="checkpoint-dataset" value={dataset} onChange={(event) => setDataset(event.target.value)}>
                  <option value="all">All datasets ({all.length})</option>
                  {datasetOptions.named.map(([name, count]) => <option key={name} value={name}>{name} ({count})</option>)}
                  {datasetOptions.unknown > 0 && <option value={NO_DATASET}>No dataset recorded ({datasetOptions.unknown})</option>}
                  {dataset !== "all" && dataset !== NO_DATASET && !datasetOptions.named.some(([name]) => name === dataset) && (
                    <option value={dataset}>{dataset} (0)</option>
                  )}
                </select>
              </div>
              <div>
                <label htmlFor="checkpoint-status">Status</label>
                <select id="checkpoint-status" value={status} onChange={(event) => setStatus(event.target.value as StatusFilter)}>
                  <option value="active">Active ({all.length - archivedCount})</option>
                  <option value="archived">Archived ({archivedCount})</option>
                  <option value="all">All ({all.length})</option>
                </select>
              </div>
              <div>
                <label htmlFor="checkpoint-from">From</label>
                <input id="checkpoint-from" type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
              </div>
              <div>
                <label htmlFor="checkpoint-to">To</label>
                <input id="checkpoint-to" type="date" value={to} onChange={(event) => setTo(event.target.value)} />
              </div>
              <button className="secondary" id="checkpoint-clear" type="button" disabled={!filtering}
                onClick={() => { setQuery(""); setFrom(""); setTo(""); setDataset("all"); setStatus("active"); }}>Clear filters</button>
              <p className="warn" id="checkpoint-filter-error" role="alert">
                {badRange ? "The start date is later than the end date." : ""}
              </p>
            </>
          ) : undefined}>
          {listError ? <p className="table-empty">{listError}</p>
            : checkpoints === null ? <p className="table-empty">Loading…</p>
              : visible.length === 0 ? (
                <p className="table-empty">{emptyText}</p>
              ) : (
                <table className="data-table" id="checkpoint-list">
                  <thead><tr><th>Name</th><th>Dataset</th><th>Results</th><th>Modified</th><th /></tr></thead>
                  <tbody>
                    {rows.map((checkpoint) => (
                      <tr key={checkpoint.name} className={`clickable${openName === checkpoint.name ? " selected" : ""}`}
                        onClick={() => setOpenName(checkpoint.name)}>
                        <td className="cell-wrap">
                          <button type="button" className="name-cell" onClick={() => setOpenName(checkpoint.name)}>{checkpoint.name}</button>
                          {checkpoint.archived && <> <span className="badge b-neutral" data-tip="Archived"
                            data-tip-hint="Put away: it is on disk but left out of the default list.">Archived</span></>}
                          {!checkpoint.ready && <> <span className="badge b-warn" data-tip="Saving…"
                            data-tip-hint="The file is still being written. It can be downloaded once it is complete.">Saving…</span></>}
                        </td>
                        <td className="muted cell-wrap">{checkpoint.dataset_name || "–"}</td>
                        <td><ResultBadges checkpoint={checkpoint} /></td>
                        <td className="muted">{formatDate(checkpoint.modified_at) || "–"}</td>
                        <td onClick={(event) => event.stopPropagation()}>
                          <div className="row-actions">
                            {checkpoint.ready && <IconLink icon="download" label={`Download ${checkpoint.name}`} tip="Download checkpoint"
                              hint="Save the weights file (.pth) to your computer." href={checkpointDownloadUrl(project.id, checkpoint.name)}
                              download={checkpoint.name} />}
                            {checkpoint.ready && project.acceptsNewAssets && (checkpoint.archived
                              ? <IconButton icon="restore" label={`Restore ${checkpoint.name}`} tip="Restore checkpoint"
                                  hint="Bring it back into the list of active checkpoints." onClick={() => void setArchived(checkpoint, false)} />
                              : <IconButton icon="archive" label={`Archive ${checkpoint.name}`} tip="Archive checkpoint"
                                  hint="Put it away: it leaves this list but stays on disk, and can be restored."
                                  onClick={() => void setArchived(checkpoint, true)} />)}
                            {checkpoint.ready && remove.isAdmin && (
                              <IconButton icon="edit" label={`Rename ${checkpoint.name}`} tip="Rename checkpoint"
                                hint="Give it another name. Runs, sessions and evaluations that used it are updated."
                                onClick={() => setRenaming({ kind: "checkpoint", name: checkpoint.name, existing: (checkpoints ?? []).map((item) => item.name) })} />
                            )}
                            {checkpoint.ready && remove.isAdmin && (
                              <IconButton icon="trash" danger label={`Delete ${checkpoint.name}`} tip="Delete checkpoint"
                                hint="Remove its weights and saved evaluations from the server for good." onClick={() => remove.ask({
                                title: `Delete ${checkpoint.name}?`, path: `checkpoints/${encodeURIComponent(checkpoint.name)}`, label: checkpoint.name,
                                message: "Its weights, its details file and the evaluation results saved for it are removed from the server. This cannot be undone.",
                              })} />
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
        </TableCard>
        {remove.dialog}
        <RenameDialog target={renaming} project={project} onClose={() => setRenaming(null)}
          onDone={async (message) => {
            toast(message);
            // The open details and the list follow the new name.
            if (renaming && openName === renaming.name) setOpenName("");
            await loadList();
          }} />
        {/* closing refreshes the list: results may have been deleted inside, and the badges count them */}
        {openName && <CheckpointView name={openName} projectId={project.id} canEvaluate={project.acceptsNewAssets}
          onClose={() => { setOpenName(""); void loadList(); }} />}
      </main>
    </>
  );
}

/** Which checkpoints have been evaluated and which visualised, readable at a glance in the list. */
function ResultBadges({ checkpoint }: { checkpoint: CheckpointEntry }) {
  const evaluations = checkpoint.evaluation_count ?? 0;
  const visualizations = checkpoint.visualization_count ?? 0;
  if (!evaluations && !visualizations) return <span className="muted">–</span>;
  const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;
  return (
    <span className="result-badges">
      {evaluations > 0 && (
        <span className="badge b-ok result-badge" data-tip="Evaluated" tabIndex={0} aria-label={`Evaluated: ${plural(evaluations, "saved evaluation")}`}
          data-tip-hint={`${plural(evaluations, "saved evaluation")}. Open the checkpoint to see the metrics.`}>
          <Icon name="chart" size={13} className="" />{evaluations}
        </span>
      )}
      {visualizations > 0 && (
        <span className="badge b-info result-badge" data-tip="Visualised" tabIndex={0} aria-label={`Visualised: ${plural(visualizations, "saved visualisation")}`}
          data-tip-hint={`${plural(visualizations, "saved visualisation")}. Open the checkpoint to see the pictures.`}>
          <Icon name="eye" size={13} className="" />{visualizations}
        </span>
      )}
    </span>
  );
}

function CheckpointView({ name, projectId, canEvaluate, onClose }: {
  name: string; projectId: number; canEvaluate: boolean; onClose: () => void;
}) {
  const project = useProject();
  const confirm = useConfirm();
  const toast = useToast();
  const { user } = useAuth();
  const [detail, setDetail] = useState<CheckpointDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [ready, setReady] = useState<ReadyDataset[] | null>(null);
  const [readyError, setReadyError] = useState("");
  const [dataset, setDataset] = useState("");
  const [gpu, setGpu] = useState<GpuReport | null>(null);
  const [gpuError, setGpuError] = useState("");
  const [job, setJob] = useState<EvaluationJob | null>(null);
  const [, setTrainingActive] = useState(false);
  // Post-processing of the anomaly map (optional, chosen per run): what to keep before the image is scored.
  const [zonesOnly, setZonesOnly] = useState(false);
  const [yoloModels, setYoloModels] = useState<YoloModel[] | null>(null);
  const [yoloError, setYoloError] = useState("");
  const [yoloModel, setYoloModel] = useState("");
  const [confidence, setConfidence] = useState("0.40");
  const [keptClasses, setKeptClasses] = useState<string[]>([]);
  const [ignoreGreen, setIgnoreGreen] = useState(false);
  const [closing, setClosing] = useState("3");
  const [iterations, setIterations] = useState("2");
  const [readiness, setReadiness] = useState<{ ready: boolean; reason: string } | null>(null);
  const loadReadiness = useCallback(async () => {
    try {
      setReadiness(await api<{ ready: boolean; reason: string }>(
        scoped(`/api/evaluation/readiness?checkpoint=${encodeURIComponent(name)}${zonesOnly ? "&zones=1" : ""}`, projectId)));
    } catch (error) {
      setReadiness({ ready: false, reason: errorMessage(error) });
    }
  }, [name, projectId, zonesOnly]);
  useEffect(() => { void loadReadiness(); }, [loadReadiness]);
  usePolling(() => void loadReadiness(), 5000);
  useLive((event) => event.type.startsWith("training.") || event.type.startsWith("evaluation."), () => void loadReadiness());
  useEffect(() => {
    if (!zonesOnly || yoloModels !== null) return;
    void (async () => {
      try {
        setYoloModels((await api<{ models: YoloModel[] }>(scoped("/api/yolo-models", projectId))).models);
        setYoloError("");
      } catch (error) {
        setYoloError(errorMessage(error));
      }
    })();
  }, [zonesOnly, yoloModels, projectId]);
  const chosenModel = yoloModels?.find((model) => model.name === yoloModel);
  function chooseModel(modelName: string) {
    setYoloModel(modelName);
    const classes = yoloModels?.find((model) => model.name === modelName)?.classes ?? [];
    const withoutCode = classes.filter((item) => !/data_?matrix/i.test(item));   // every class but the DataMatrix code, as the script does
    setKeptClasses(withoutCode.length ? withoutCode : classes);
  }
  function toggleClass(item: string, on: boolean) {
    setKeptClasses((current) => (on ? [...current, item] : current.filter((other) => other !== item)));
  }
  const [evalError, setEvalError] = useState("");
  const [statusError, setStatusError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const baselineFinish = useRef("");
  const watchFinish = useRef(false);

  const loadDetail = useCallback(async (quiet = false) => {
    try {
      const next = await api<CheckpointDetail>(scoped(`/api/checkpoint?name=${encodeURIComponent(name)}`, projectId));
      setDetail(next);
      setJob(next.evaluation_job);
      setTrainingActive(next.training_active);
      setDetailError("");
      if (!quiet) setEvalError("");
    } catch (error) {
      setDetailError(errorMessage(error));
    }
  }, [name, projectId]);

  const refreshGpu = useCallback(async () => {
    try {
      setGpu(await api<GpuReport>("/api/gpu"));
      setGpuError("");
    } catch (error) {
      setGpuError(errorMessage(error));
    }
  }, []);

  useEffect(() => {
    void loadDetail();
    void refreshGpu();
    api<{ datasets: ReadyDataset[] }>(scoped("/api/ready", projectId))
      .then((payload) => setReady(payload.datasets || []))
      .catch((error) => setReadyError(errorMessage(error)));
  }, [loadDetail, refreshGpu, projectId]);

  // Prefer the dataset the checkpoint was trained on, else keep the choice.
  useEffect(() => {
    if (!ready?.length) return;
    setDataset((current) => {
      if (current && ready.some((item) => item.path === current)) return current;
      const preferred = detail?.dataset.path;
      if (preferred && ready.some((item) => item.path === preferred)) return preferred;
      return ready[0].path;
    });
  }, [ready, detail]);

  // Reload the metrics once an evaluation of this checkpoint finishes.
  useEffect(() => {
    if (!job || job.checkpoint_name !== name || job.project?.id !== projectId) return;
    if (job.status === "finished" && job.finished_at && job.finished_at !== baselineFinish.current) {
      const reload = watchFinish.current;
      baselineFinish.current = job.finished_at;
      watchFinish.current = false;
      if (reload) void loadDetail(true);
    } else if (isActive(job)) {
      watchFinish.current = true;
    }
  }, [job, name, projectId, loadDetail]);

  // An evaluation started or finished, or this checkpoint changed (anyone, anywhere): refresh the details quietly.
  useLive((event) => event.project_id === projectId && (event.type.startsWith("evaluation.")
    || (event.type.startsWith("checkpoint.") && event.name === name)), () => void loadDetail(true));

  usePolling(async (tick) => {
    if (tick === 1) return; // the first load happens above
    if (tick % 5 === 0) void refreshGpu();
    try {
      const status = await api<EvaluationStatus>("/api/evaluation");
      setJob(status.job);
      setTrainingActive(status.training_active);
      setStatusError("");
    } catch (error) {
      setStatusError(errorMessage(error));
    }
  }, 3000);

  async function removeEvaluation(run: string) {
    if (!await confirm({ title: `Delete ${run}?`, message: "Its metrics and settings are removed from the server. This cannot be undone.",
      confirmLabel: "Delete", danger: true })) return;
    try {
      await api(`/api/projects/${projectId}/checkpoints/${encodeURIComponent(name)}/evaluations/${run}`, { method: "DELETE" });
      toast(`${run} deleted`);
      await loadDetail(true);
    } catch (error) {
      setEvalError(errorMessage(error));
    }
  }

  async function start(event: FormEvent) {
    event.preventDefault();
    setEvalError("");
    if (!dataset) return;
    setSubmitting(true);
    try {
      const radius = Number(closing);
      const repeat = Number(iterations);
      const postprocess = zonesOnly || ignoreGreen
        ? {
          zones: zonesOnly ? { model: yoloModel, confidence: Number(confidence), classes: orderedClasses } : false,
          green: ignoreGreen,
          closing_radius: Number.isInteger(radius) ? radius : 3,
          closing_iterations: Number.isInteger(repeat) ? repeat : 2,
        } : undefined;
      const payload = await api<{ job: EvaluationJob }>("/api/evaluate", {
        method: "POST", body: { project_id: projectId, checkpoint: name, dataset_path: dataset, postprocess },
      });
      setJob(payload.job);
      setTrainingActive(false);
    } catch (error) {
      setEvalError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  async function stop() {
    const ok = await confirm({
      title: "Stop evaluation", message: "Stop this evaluation? Metrics already saved stay on the server.",
      confirmLabel: "Stop evaluation", danger: true,
    });
    if (!ok) return;
    try {
      setJob((await api<{ job: EvaluationJob }>("/api/evaluation/stop", { method: "POST" })).job);
    } catch (error) {
      setEvalError(errorMessage(error));
    }
  }

  // One evaluation runs at a time on the GPU, whatever its project.
  const mine = Boolean(job && job.checkpoint_name === name && job.project?.id === projectId);
  const visualizing = job?.kind === "visualization";
  // A visualization of this checkpoint holds the GPU slot too, but it is not an evaluation of it.
  const runningHere = isActive(job) && mine && !visualizing;
  const runningElsewhere = isActive(job) && (!mine || visualizing);
  const elsewhereLabel = job?.project && job.project.id !== projectId
    ? `${job.checkpoint_name} (${job.project.client_name} / ${job.project.name})` : job?.checkpoint_name;
  // The server decides from measured memory: an evaluation may run next to a training when it fits with a margin.
  const gpuWait = readiness && !readiness.ready ? readiness.reason : "";
  const orderedClasses = (chosenModel?.classes ?? []).filter((item) => keptClasses.includes(item));
  const zonesMissing = zonesOnly && (!chosenModel || !orderedClasses.length);
  const blocked = !canEvaluate || Boolean(gpuWait) || !readiness || runningHere || runningElsewhere || !dataset || submitting || zonesMissing;
  const startTitle = !canEvaluate ? "This project is archived."
    : runningElsewhere ? `${visualizing ? "A visualization" : "An evaluation"} is already running for ${elsewhereLabel}.`
    : gpuWait || (!dataset ? "Choose a ready dataset."
      : zonesMissing ? "Choose the YOLO model that finds the zones, and at least one class to keep." : "Run evaluation on this checkpoint");
  const statusText = statusError || (!job || visualizing || (!mine && !isActive(job)) ? ""
    : !mine ? `An evaluation is already running for ${elsewhereLabel}.`
      : job.status === "failed" ? job.error || "Evaluation failed."
        : job.status === "stopped" ? job.error || "Evaluation was stopped."
          : EVAL_LABELS[job.status] || "Evaluation is running.");

  return (
    <Modal id="detail-view" open onClose={onClose} title={detail?.name ?? name}
      meta={detail ? `${detail.path} · ${formatBytes(detail.size_bytes)} · ${formatDate(detail.modified_at)}` : ""}>
      <section className="card" aria-labelledby="dataset-heading">
        <h2 id="dataset-heading">Training dataset</h2>
        <div id="training-dataset">{detailError || (!detail ? "Loading…" : <TrainingDataset detail={detail} />)}</div>
      </section>
      <section className="card" aria-labelledby="details-heading">
        <h2 id="details-heading">Training details</h2>
        <div id="training-details">{detail && <TrainingDetails training={detail.training} />}</div>
      </section>
      <section className="card" aria-labelledby="metrics-heading">
        <h2 id="metrics-heading">Metrics</h2>
        <div id="metrics">{detail && <Metrics evaluations={detail.evaluations} onDelete={user?.isAdmin ? removeEvaluation : undefined} />}</div>
      </section>
      <section className="card" aria-labelledby="evaluation-heading">
        <h2 id="evaluation-heading">Evaluation</h2>
        <div id="eval-gpu"><GpuSummary report={gpu} error={gpuError} /></div>
        <form id="eval-form" onSubmit={start}>
          <label htmlFor="eval-dataset">Dataset</label>
          <select id="eval-dataset" required value={dataset} disabled={runningHere || runningElsewhere}
            onChange={(event) => setDataset(event.target.value)}>
            {(ready ?? []).map((item) => (
              <option key={item.path} value={item.path}>
                {item.relative} · train/good {item.train_good}, test/bad {item.test_bad}
              </option>
            ))}
          </select>
          <fieldset className="postprocess" id="eval-postprocess" disabled={runningHere || runningElsewhere}>
            <legend>Post-processing <span className="meta">(optional)</span></legend>
            <label className="check">
              <input type="checkbox" id="pp-zones" checked={zonesOnly} onChange={(event) => setZonesOnly(event.target.checked)} />
              Keep anomalies only inside the zones
            </label>
            {zonesOnly && (
              <div className="pp-sub" id="pp-yolo">
                <label htmlFor="pp-yolo-model">YOLO model that finds the zones
                  <select id="pp-yolo-model" value={yoloModel} onChange={(event) => chooseModel(event.target.value)}>
                    <option value="">{yoloModels === null && !yoloError ? "Loading the YOLO models…" : "Choose a YOLO model"}</option>
                    {(yoloModels ?? []).map((model) => (
                      <option key={model.name} value={model.name} disabled={!model.classes}>
                        {model.name}{model.classes ? ` · ${model.classes.join(", ")}` : " · cannot be read"}
                      </option>
                    ))}
                  </select>
                </label>
                {yoloError && <p className="warn" role="alert">{yoloError}</p>}
                {yoloModels && !yoloModels.length && (
                  <p className="meta" id="pp-yolo-none">This project has no YOLO model yet: put its .pt files in its yolo_models folder.</p>
                )}
                <label className="pp-radius" htmlFor="pp-confidence">YOLO confidence (0.01 to 0.99)
                  <input id="pp-confidence" type="number" min={0.01} max={0.99} step={0.01} value={confidence}
                    onChange={(event) => setConfidence(event.target.value)} />
                </label>
                {chosenModel?.classes && (
                  <div className="pp-classes" id="pp-classes" role="group" aria-label="Classes to keep">
                    <span className="meta">Classes to keep (the others are zeroed on the map)</span>
                    {chosenModel.classes.map((item) => (
                      <label className="check" key={item}>
                        <input type="checkbox" checked={keptClasses.includes(item)} onChange={(event) => toggleClass(item, event.target.checked)} />
                        {item}
                      </label>
                    ))}
                  </div>
                )}
              </div>
            )}
            <label className="check">
              <input type="checkbox" id="pp-green" checked={ignoreGreen} onChange={(event) => setIgnoreGreen(event.target.checked)} />
              Ignore anomalies on the green board
            </label>
            {ignoreGreen && (
              <div className="pp-sub">
                <label className="pp-radius" htmlFor="pp-closing">Closing radius (fills small holes in the green, 0 to 15)
                  <input id="pp-closing" type="number" min={0} max={15} step={1} value={closing}
                    onChange={(event) => setClosing(event.target.value)} />
                </label>
                <label className="pp-radius" htmlFor="pp-iterations">Closing iterations (1 to 5)
                  <input id="pp-iterations" type="number" min={1} max={5} step={1} value={iterations}
                    disabled={closing === "0"} onChange={(event) => setIterations(event.target.value)} />
                </label>
              </div>
            )}
            <p className="meta" id="pp-note">
              {zonesOnly || ignoreGreen
                ? `${zonesOnly ? "YOLO looks for the zones on the whole card; " : ""}the checkpoint runs on the whole image as it is, then ${
                  zonesOnly ? "the map outside the best zone of each kept class is set to 0" : ""}${zonesOnly && ignoreGreen ? " and " : ""}${
                  ignoreGreen ? "the map on the green board is set to 0" : ""}. The image score is the top 1% of what is left. For plain RGB datasets.`
                : "None: the whole map counts, as the checkpoint was trained and evaluated."}
            </p>
          </fieldset>
          <p className="meta" id="eval-dataset-note">
            {readyError || (ready && !ready.length
              ? <>No ready dataset in this project yet. Split one on the <Link to={projectPath(projectId, "datasets")}>Datasets</Link> page.</>
              : "Evaluation scores this checkpoint on the test images of the project dataset you choose.")}
          </p>
          <p className="warn" id="eval-error" role="alert">{evalError}</p>
          <div className="actions">
            <button id="start-eval" type="submit" disabled={blocked} title={startTitle}>Run evaluation</button>
            {runningHere && <button className="secondary" id="stop-eval" type="button" onClick={stop}>Stop evaluation</button>}
          </div>
          {readiness && !runningHere && (
            <p className={readiness.ready ? "meta" : "warn"} id="eval-readiness">{readiness.reason}</p>
          )}
        </form>
        <div id="eval-status" className="note">{statusText}</div>
        {mine && !visualizing && job?.log_tail && <pre id="eval-log">{job.log_tail}</pre>}
      </section>
      <VisualizePanel name={name} project={project} ready={ready} readyError={readyError}
        defaultDataset={dataset} readiness={readiness} job={job} canStart={canEvaluate} onJob={setJob} />
    </Modal>
  );
}

function CountChips({ dataset }: { dataset: CheckpointDetail["dataset"] }) {
  const chips = ([["train/good", dataset.train_good], ["test/good", dataset.test_good], ["test/bad", dataset.test_bad],
    ["masks", dataset.ground_truth_bad]] as [string, unknown][]).filter(([, count]) => count !== null && count !== undefined && count !== "");
  if (!chips.length) return null;
  return <div className="counts">{chips.map(([label, count]) => <span key={label}>{label} {String(count)}</span>)}</div>;
}

function TrainingDataset({ detail }: { detail: CheckpointDetail }) {
  const dataset = detail.dataset;
  if (!dataset?.recorded_path) return <p className="meta">This checkpoint has no saved training dataset.</p>;
  return (
    <>
      {dataset.available ? (
        <>
          <p className="ok">Available for evaluation.</p>
          <p>{dataset.relative || dataset.path}</p>
        </>
      ) : (
        <>
          <p>{dataset.recorded_path}</p>
          <p className="meta">This dataset is not among this project's datasets. Choose another ready dataset below.</p>
        </>
      )}
      <CountChips dataset={dataset} />
    </>
  );
}

function TrainingDetails({ training }: { training: CheckpointDetail["training"] }) {
  const rows = TRAINING_LABELS.filter(([key]) => training[key] !== undefined && training[key] !== null && training[key] !== "");
  if (!rows.length) {
    return <p className="meta">This checkpoint has no saved training record. Evaluation can still run on a ready dataset.</p>;
  }
  return (
    <dl className="detail-grid">
      {rows.flatMap(([key, label]) => {
        let value: unknown = training[key];
        if (key === "final_loss") value = formatNumber(value, 6);
        else if (key === "created_at_utc" || key === "completed_at_utc") value = formatDate(value);
        else if (key === "experiment_dir" && training.experiment_exists === false) value = `${value} (folder removed)`;
        return [<dt key={`${key}-t`}>{label}</dt>, <dd key={`${key}-d`}>{String(value)}</dd>];
      })}
    </dl>
  );
}

interface SavedPostprocess {
  label?: string;
  zones?: false | { model: string; confidence: number; classes: string[]; ignored_classes: string[] };
  green?: boolean; closing_radius?: number; closing_iterations?: number;
}
interface PostprocessSummary {
  images?: number; zones_found?: number | null; no_zone_full_map?: number | null; ignored_zeroed?: number | null; green_zeroed?: number | null;
}

/** What post-processing a saved evaluation ran with, and what it did to its images. */
function PostprocessNote({ metrics }: { metrics: Record<string, unknown> }) {
  const post = metrics.postprocess as SavedPostprocess | undefined;
  if (typeof post?.label !== "string") return null;
  const summary = metrics.postprocess_summary as PostprocessSummary | undefined;
  const zones = post.zones && typeof post.zones === "object" ? post.zones : null;
  const done = [
    zones && summary?.zones_found != null ? `zones found on ${summary.zones_found} of ${summary.images} images` : "",
    zones && summary?.no_zone_full_map ? `no zone found on ${summary.no_zone_full_map} (their whole map counted)` : "",
    post.green && summary?.green_zeroed != null ? `green zeroed on ${summary.green_zeroed}` : "",
  ].filter(Boolean);
  return (
    <div className="meta pp-note">
      <p>Post-processing: {post.label}</p>
      {zones && <p>YOLO model {zones.model}, confidence {Number(zones.confidence).toFixed(2)}; kept {zones.classes.join(", ")}
        {zones.ignored_classes.length ? `; ignored ${zones.ignored_classes.join(", ")}` : ""}</p>}
      {done.length > 0 && <p>{done.join("; ")}</p>}
    </div>
  );
}

/** A multi-class evaluation: the numbers above are the mean over the categories, each category's own are here. */
function CategoryTable({ metrics }: { metrics: Record<string, unknown> }) {
  const categories = metrics.categories as Record<string, Record<string, unknown>> | undefined;
  if (!metrics.multi_class || !categories || typeof categories !== "object") return null;
  const names = Object.keys(categories);
  const columns = METRIC_LABELS.filter(([key]) => key !== "Optimal_Threshold_F1"
    && names.some((name) => typeof categories[name]?.[key] === "number"));
  return (
    <>
      <p className="meta">Mean over {names.length} categories ({names.join(", ")}); each category is evaluated on its own test images.</p>
      <div className="table-scroll">
        <table>
          <thead>
            <tr><th scope="col">Category</th>{columns.map(([key, label]) => <th key={key} scope="col">{label}</th>)}<th scope="col">Test images</th></tr>
          </thead>
          <tbody>
            {names.map((name) => (
              <tr key={name}>
                <th scope="row">{name}</th>
                {columns.map(([key]) => <td key={key} className="num">{formatNumber(categories[name]?.[key])}</td>)}
                <td className="muted">{String(categories[name]?.test_good ?? 0)} good · {String(categories[name]?.test_bad ?? 0)} bad</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Metrics({ evaluations, onDelete }: { evaluations: SavedEvaluation[]; onDelete?: (run: string) => void }) {
  if (!evaluations?.length) return <p className="meta">No evaluation has been saved for this checkpoint yet.</p>;
  return (
    <>
      {evaluations.map((evaluation) => {
        const metrics = evaluation.metrics || {};
        const scores = METRIC_LABELS.filter(([key]) => metrics[key] !== undefined && metrics[key] !== null);
        const when = formatDate(evaluation.created_at_utc);
        return (
          <article className="metric-block" key={`${evaluation.label}-${evaluation.created_at_utc}`}>
            <div className="metric-head">
              <h3>{evaluation.label}{when ? ` · ${when}` : ""}</h3>
              {onDelete && evaluation.run && (
                <IconButton icon="trash" danger label={`Delete ${evaluation.run}`} tip="Delete evaluation"
                  hint="Remove its metrics and settings from the server." onClick={() => onDelete(evaluation.run!)} />
              )}
            </div>
            {evaluation.dataset_path && <p className="meta">{evaluation.dataset_path}</p>}
            <PostprocessNote metrics={metrics} />
            {typeof metrics.reason === "string" && <p className="meta">{metrics.reason}</p>}
            {scores.length > 0 && (
              <div className="metric-grid">
                {scores.map(([key, label]) => (
                  <div key={key}><span>{label}</span><strong>{formatNumber(metrics[key])}</strong></div>
                ))}
              </div>
            )}
            <CategoryTable metrics={metrics} />
            {metrics.test_samples !== undefined && (
              <p className="meta">
                {String(metrics.test_samples)} test images
                {metrics.test_good !== undefined ? ` · good ${String(metrics.test_good)}` : ""}
                {metrics.test_bad !== undefined ? ` · bad ${String(metrics.test_bad)}` : ""}
              </p>
            )}
          </article>
        );
      })}
    </>
  );
}

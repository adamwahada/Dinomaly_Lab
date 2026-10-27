import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { api, errorMessage } from "../api/client";
import type { DefaultsResponse, GpuReport, JobResponse, ReadyDataset, TrainingJob, TrainResponse } from "../api/types";
import { about, useLatest, useLive } from "../app/live";
import { ArchivedNotice, projectPath, scoped, useProject } from "../app/project";
import { useConfirm } from "../components/ConfirmDialog";
import { GpuSummary } from "../components/GpuSummary";
import { PageHeader } from "../components/PageHeader";
import { ReadyDatasets } from "../components/ReadyDatasets";
import { useToast } from "../components/ToastProvider";
import { usePolling } from "../lib/usePolling";

const ACTIVE = ["starting", "running", "stopping"];
const LAYER_GROUPS: [number, string][] = [
  [0, "Layer to layer: 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7"],
  [1, "One group: 0–7"],
  [2, "Two groups: 0–3 | 4–7"],
  [3, "Three groups: 0–2 | 3–5 | 6–7"],
  [4, "Four groups: 0–1 | 2–3 | 4–5 | 6–7"],
  [11, "Sparse, one layer: 7"],
  [12, "Sparse, two layers: 3 | 7"],
  [14, "Sparse, four layers: 1 | 3 | 5 | 7"],
];
const STATUS_TEXT: Record<string, string> = {
  running: "Training is running.",
  finished: "Training finished.",
  failed: "Training failed.",
  stopped: "Training was stopped.",
  stopping: "Stopping training.",
};
const NUMBER_FIELDS = ["total_iters", "batch_size", "image_size", "crop_size", "dropout", "loose_ratio", "seed",
  "workers", "lc"] as const;

interface MemoryEstimate {
  backbone: string; need_mib: number; total_mib: number | null; usable_mib: number | null;
  fits: boolean | null; max_batch: number | null; message: string;
}
const gb = (mib: number) => `${(mib / 1024).toFixed(1)} GB`;

type Form = Record<"family" | "size" | "input_mode" | "checkpoint_name" | (typeof NUMBER_FIELDS)[number], string>;

function formFromDefaults(defaults: DefaultsResponse["defaults"]): Form {
  return {
    family: defaults.family, size: defaults.size, input_mode: defaults.input_mode, checkpoint_name: "",
    total_iters: String(defaults.total_iters), batch_size: String(defaults.batch_size),
    image_size: String(defaults.image_size), crop_size: String(defaults.crop_size),
    dropout: String(defaults.dropout), loose_ratio: String(defaults.loose_ratio), seed: String(defaults.seed),
    workers: String(defaults.workers), lc: String(defaults.lc),
  };
}

function notify(job: TrainingJob, announced: React.MutableRefObject<string>) {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  if (job.status !== "finished" || !job.finished_at || announced.current === job.finished_at) return;
  new Notification("Dinomaly training finished", { body: job.checkpoint_saved });
  announced.current = job.finished_at;
}

export function TrainPage() {
  const project = useProject();
  const confirm = useConfirm();
  const toast = useToast();
  const [defaults, setDefaults] = useState<DefaultsResponse | null>(null);
  const [defaultsError, setDefaultsError] = useState("");
  const [form, setForm] = useState<Form | null>(null);
  const [datasets, setDatasets] = useState<ReadyDataset[] | null>(null);
  const [datasetsError, setDatasetsError] = useState("");
  const [selected, setSelected] = useState<ReadyDataset | null>(null);
  const [gpu, setGpu] = useState<GpuReport | null>(null);
  const [gpuError, setGpuError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [job, setJob] = useState<TrainingJob | null>(null);
  const [jobError, setJobError] = useState("");
  const [trainError, setTrainError] = useState("");
  const [result, setResult] = useState<"started" | "queued" | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [banner, setBanner] = useState("");
  const announced = useRef("");

  useEffect(() => {
    api<DefaultsResponse>(scoped("/api/defaults", project.id))
      .then((payload) => {
        setDefaults(payload);
        setForm((current) => current ?? formFromDefaults(payload.defaults));
      })
      .catch((error) => setDefaultsError(errorMessage(error)));
  }, [project.id]);

  const latest = useLatest();
  const loadReady = useCallback(async () => {
    const ticket = latest.take();
    try {
      const payload = await api<{ datasets: ReadyDataset[] }>(scoped("/api/ready", project.id));
      if (latest.isLatest(ticket)) { setDatasets(payload.datasets); setDatasetsError(""); }
    } catch (error) {
      if (latest.isLatest(ticket)) setDatasetsError(errorMessage(error));
    }
  }, [project.id, latest]);
  useEffect(() => { void loadReady(); }, [loadReady]);
  // Datasets added, split, cloned or removed by anyone: the list follows; the selected one and the form do not change.
  useLive(about(["dataset"], project.id), () => void loadReady());

  const refreshGpu = useCallback(async (fresh: boolean) => {
    try {
      setGpu(await api<GpuReport>(fresh ? "/api/gpu?fresh=1" : "/api/gpu"));
      setGpuError("");
    } catch (error) {
      setGpuError(errorMessage(error));
    }
  }, []);

  const showJob = useCallback((next: TrainingJob | null) => {
    setJob(next);
    if (next) notify(next, announced);
  }, []);

  const pollJob = useCallback(async () => {
    try {
      showJob((await api<JobResponse>("/api/job")).job);
      setJobError("");
    } catch (error) {
      setJobError(errorMessage(error));
    }
  }, [showJob]);
  usePolling(async (tick) => {
    if (tick === 1 || tick % 5 === 0) await refreshGpu(false);
    await pollJob();
  }, 3000);
  // A run was queued, started or finished (by anyone): show it now rather than at the next poll.
  useLive(about(["training"]), () => { void pollJob(); void refreshGpu(false); }, 150);

  const running = Boolean(job && ACTIVE.includes(job.status));
  // The GPU runs one training at a time, for any project; this page follows the ones of its project.
  const active = running && job?.project?.id === project.id;
  const elsewhere = running && !active ? job : null;
  const queueMode = Boolean(gpu?.busy) || running;

  // What these settings need on the GPU (the server knows its measured numbers): shown before anything is started.
  const [memory, setMemory] = useState<MemoryEstimate | null>(null);
  const [memoryError, setMemoryError] = useState("");
  const memoryAsk = useLatest();
  const memoryKey = form ? `${form.family}|${form.size}|${form.crop_size}|${form.batch_size}` : "";
  useEffect(() => {
    if (!form) return;
    const ticket = memoryAsk.take();
    const timer = window.setTimeout(() => {
      const query = new URLSearchParams({ family: form.family, size: form.size, crop_size: form.crop_size, batch_size: form.batch_size });
      api<MemoryEstimate>(`/api/training/estimate?${query}`)
        .then((answer) => { if (memoryAsk.isLatest(ticket)) { setMemory(answer); setMemoryError(""); } })
        .catch((error) => { if (memoryAsk.isLatest(ticket)) { setMemory(null); setMemoryError(errorMessage(error)); } });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [memoryKey]); // eslint-disable-line react-hooks/exhaustive-deps -- only the four settings that decide the memory
  const tooBig = memory?.fits === false;

  function update(field: keyof Form, value: string) {
    setForm((current) => (current ? { ...current, [field]: value } : current));
  }

  function select(dataset: ReadyDataset) {
    setSelected(dataset);
    setForm((current) => (current && !current.checkpoint_name.trim() ? { ...current, checkpoint_name: dataset.name } : current));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setResult(null);
    if (!selected || !form) {
      setTrainError("Select a ready dataset first.");
      return;
    }
    if (typeof Notification !== "undefined" && Notification.permission === "default") void Notification.requestPermission();
    setSubmitting(true);
    const body: Record<string, unknown> = { ...form, dataset_path: selected.path, project_id: project.id };
    NUMBER_FIELDS.forEach((key) => { body[key] = Number(form[key]); });
    try {
      const response = await api<TrainResponse>("/api/train", { method: "POST", body });
      setTrainError("");
      if (response.job) showJob(response.job);
      if (response.started) {
        setResult("started");
        toast("Training started.");
      } else if (response.queued) {
        setResult("queued");
        toast("Training added to the queue.");
      }
    } catch (error) {
      setTrainError(errorMessage(error));
    } finally {
      setSubmitting(false);
    }
  }

  async function stop() {
    const ok = await confirm({
      title: "Stop training", message: "Stop this training? The experiment folder stays on the server.",
      confirmLabel: "Stop training", danger: true,
    });
    if (!ok) return;
    try {
      showJob((await api<JobResponse>("/api/stop", { method: "POST" })).job);
      setBanner("");
      toast("Training stopped. Logs stay in Sessions.");
      await refreshGpu(true);
    } catch (error) {
      setBanner(errorMessage(error));
    }
  }

  async function remove() {
    if (!job?.experiment_dir) return;
    const ok = await confirm({
      title: "Delete this experiment",
      message: `Stop this training and remove ${job.experiment_dir}? The run stops and the folder is deleted, so it is not saved in Sessions.`,
      confirmLabel: "Delete experiment", danger: true,
    });
    if (!ok) return;
    try {
      showJob((await api<{ job: TrainingJob | null }>("/api/delete", {
        method: "POST", body: { experiment_dir: job.experiment_dir },
      })).job);
      setBanner("");
      toast("Experiment deleted.");
      await refreshGpu(true);
    } catch (error) {
      setBanner(errorMessage(error));
    }
  }

  async function refreshClicked() {
    setRefreshing(true);
    try {
      await refreshGpu(true);
    } finally {
      setRefreshing(false);
    }
  }

  const family = form && defaults?.families[form.family];
  const backbone = family && form ? family.pattern.replace("{size}", form.size) : "";
  const checkpointFile = (() => {
    const name = form?.checkpoint_name.trim() || "<name>";
    return name.endsWith(".pth") ? name : `${name}.pth`;
  })();
  const official = Boolean(form && defaults && Number(form.dropout) === defaults.defaults.dropout
    && Number(form.loose_ratio) === defaults.defaults.loose_ratio && Number(form.seed) === defaults.defaults.seed
    && Number(form.workers) === defaults.defaults.workers);

  return (
    <>
      <PageHeader title="Train" />
      <main>
        <ArchivedNotice project={project} />
        {elsewhere && (
          <p className="banner" id="training-elsewhere">
            The GPU is training {elsewhere.project ? `${elsewhere.project.client_name} / ${elsewhere.project.name}` : "another project"}
            {elsewhere.project && <> (<Link to={projectPath(elsewhere.project.id, "train")}>follow it</Link>)</>}.
            New runs are added to the queue.
          </p>
        )}
        <section className="card" aria-labelledby="gpu-heading">
          <h2 id="gpu-heading">GPU</h2>
          <div id="gpu-summary"><GpuSummary report={gpu} error={gpuError} /></div>
          <div className="actions">
            <button className="secondary" type="button" disabled={refreshing} onClick={refreshClicked}>Refresh GPU</button>
          </div>
        </section>

        <div className="grid">
          <ReadyDatasets datasets={datasets} error={datasetsError} selected={selected} onSelect={select} project={project} />

          <section className="card" aria-labelledby="new-training-heading">
            <h2 id="new-training-heading">New training</h2>
            {defaultsError && <p className="warn">{defaultsError}</p>}
            {form && defaults && (
              <form id="train-form" onSubmit={submit}>
                <label htmlFor="dataset">Selected dataset</label>
                <input id="dataset" readOnly required placeholder="Select a dataset on the left" value={selected?.path ?? ""} />
                {selected && datasets && !datasets.some((item) => item.path === selected.path) && (
                  <p className="warn" id="selected-gone">This dataset is no longer ready for training (it was changed or removed).</p>
                )}
                <label htmlFor="checkpoint">Checkpoint name</label>
                <input id="checkpoint" required placeholder="f2_bottom_v1" value={form.checkpoint_name}
                  onChange={(event) => update("checkpoint_name", event.target.value)} />
                <p className="meta" id="checkpoint-preview">
                  When training finishes this is copied to {defaults.checkpoint_root}/{checkpointFile}
                </p>
                <div className="row">
                  <div>
                    <label htmlFor="family">Backbone</label>
                    <select id="family" value={form.family} onChange={(event) => update("family", event.target.value)}>
                      {Object.entries(defaults.families).map(([key, value]) => <option key={key} value={key}>{value.label}</option>)}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="size">Model size</label>
                    <select id="size" value={form.size} onChange={(event) => update("size", event.target.value)}>
                      {defaults.sizes.map((size) => <option key={size} value={size}>{size}</option>)}
                    </select>
                  </div>
                </div>
                <p className="meta" id="backbone-preview">
                  Backbone name: {backbone}.{form.family === "dinov3" && form.size === "small"
                    ? " The official small DINOv3 name loads the base weights." : ""}
                </p>
                <div className="row">
                  <NumberField id="iters" label="Iterations" min={1} value={form.total_iters} onChange={(v) => update("total_iters", v)} />
                  <NumberField id="batch" label="Batch size" min={1} value={form.batch_size} onChange={(v) => update("batch_size", v)} />
                </div>
                <div className="row">
                  <NumberField id="image-size" label="Image size" min={1} value={form.image_size} onChange={(v) => update("image_size", v)} />
                  <NumberField id="crop-size" label="Crop size" min={1} value={form.crop_size} onChange={(v) => update("crop_size", v)} />
                </div>
                <details>
                  <summary id="advanced-summary">
                    {official ? "Official defaults" : "Changed"}: dropout {form.dropout}, loose ratio {form.loose_ratio},
                    {" "}seed {form.seed}, workers {form.workers}
                  </summary>
                  <div className="row">
                    <NumberField id="dropout" label="Dropout" step="0.01" value={form.dropout} onChange={(v) => update("dropout", v)} />
                    <NumberField id="loose" label="Loose ratio" step="0.01" value={form.loose_ratio} onChange={(v) => update("loose_ratio", v)} />
                  </div>
                  <div className="row">
                    <NumberField id="seed" label="Seed" value={form.seed} onChange={(v) => update("seed", v)} />
                    <NumberField id="workers" label="Workers" min={0} value={form.workers} onChange={(v) => update("workers", v)} />
                  </div>
                  <label htmlFor="lc">Layer grouping</label>
                  <select id="lc" value={form.lc} onChange={(event) => update("lc", event.target.value)}>
                    {LAYER_GROUPS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                  <label htmlFor="input-mode">Input mode</label>
                  <select id="input-mode" value={form.input_mode} onChange={(event) => update("input_mode", event.target.value)}>
                    {defaults.input_modes.map((mode) => <option key={mode} value={mode}>{mode}</option>)}
                  </select>
                </details>
                <p className={tooBig ? "warn" : "meta"} id="train-memory" role={tooBig ? "alert" : "status"}>
                  {memoryError ? memoryError
                    : !memory ? "Estimating the GPU memory…"
                      : memory.fits === false ? memory.message
                        : memory.fits === null ? "The GPU could not be queried, so its memory is not estimated."
                          : `Estimated GPU memory: ${gb(memory.need_mib)} of the ${gb(memory.usable_mib ?? 0)} this GPU can offer`
                            + (memory.max_batch ? `. At this crop size, up to batch size ${memory.max_batch} fits.` : ".")}
                </p>
                <p className="warn" id="train-error" role="alert">{trainError}</p>
                {result === "started" && <p className="ok" id="train-ok">Training started.</p>}
                {result === "queued" && (
                  <p className="ok" id="train-ok">
                    Added to the queue. <Link to="/queue">Open the training queue</Link> to review or reorder it.
                  </p>
                )}
                <div className="actions">
                  <button id="start" type="submit" disabled={!selected || submitting || !project.acceptsNewAssets || tooBig}
                    title={!project.acceptsNewAssets ? "This project is archived"
                      : tooBig ? "These settings need more GPU memory than this GPU has"
                      : !selected ? "Select a ready dataset first"
                      : queueMode ? "Queue this training until the GPU is free" : "Start training on the selected dataset"}>
                    {selected && queueMode ? "Add to queue" : "Start training"}
                  </button>
                </div>
              </form>
            )}
          </section>
        </div>

        {active && job && <Progress job={job} error={jobError} banner={banner} onStop={stop} onDelete={remove} />}
      </main>
    </>
  );
}

function NumberField({ id, label, value, onChange, min, step }: {
  id: string; label: string; value: string; onChange: (value: string) => void; min?: number; step?: string;
}) {
  return (
    <div>
      <label htmlFor={id}>{label}</label>
      <input id={id} type="number" min={min} step={step} value={value} onChange={(event) => onChange(event.target.value)} />
    </div>
  );
}

function Progress({ job, error, banner, onStop, onDelete }: {
  job: TrainingJob; error: string; banner: string; onStop: () => void; onDelete: () => void;
}) {
  const total = Number(job.config.total_iters ?? 0);
  const progress = job.progress ?? { percent: 0, iteration: 0, total };
  const percent = job.status === "finished" ? 100 : progress.percent || 0;
  return (
    <section className="card" id="progress-card" aria-labelledby="progress-heading">
      <h2 id="progress-heading">Progress</h2>
      <div id="progress-status" className="note">{error || STATUS_TEXT[job.status] || "Training is starting."}</div>
      <div className="bar" role="progressbar" aria-label="Training progress" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
        <span id="progress-fill" style={{ width: `${percent}%` }} />
      </div>
      <p className="meta" id="progress-text">
        {progress.iteration || 0} / {progress.total || total} iterations · {percent}%
      </p>
      <p className="meta" id="experiment-path">{job.experiment_dir ? `Experiment: ${job.experiment_dir}` : ""}</p>
      <div className="actions">
        {(job.status === "running" || job.status === "starting") && (
          <button className="secondary" type="button" onClick={onStop}>Stop training</button>
        )}
        {job.experiment_dir && (
          <button className="danger" type="button" onClick={onDelete}>Delete this experiment</button>
        )}
      </div>
      {banner && <div id="done-banner" className="banner bad" role="alert">{banner}</div>}
      <pre id="log">{job.log_tail || ""}</pre>
    </section>
  );
}

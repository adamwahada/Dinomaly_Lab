import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import { api, errorMessage } from "../api/client";
import type { Project, ProjectRef, QueueJob, QueueSnapshot } from "../api/types";
import { projectPath } from "../app/project";
import { useConfirm } from "../components/ConfirmDialog";
import { Modal } from "../components/Modal";
import { PageHeader } from "../components/PageHeader";
import { useToast } from "../components/ToastProvider";
import { formatDate, launcherName } from "../lib/format";
import { usePolling } from "../lib/usePolling";
import { about, useLatest, useLive } from "../app/live";

const DETAIL_FIELDS: [string, string][] = [
  ["dataset_path", "Dataset"],
  ["backbone", "Backbone"],
  ["family", "Family"],
  ["size", "Size"],
  ["requested_checkpoint_name", "Requested checkpoint"],
  ["checkpoint_name", "Checkpoint name"],
  ["total_iters", "Iterations"],
  ["batch_size", "Batch size"],
  ["image_size", "Image size"],
  ["crop_size", "Crop size"],
  ["lc", "Layer grouping"],
  ["input_mode", "Input mode"],
  ["dropout", "Dropout"],
  ["loose_ratio", "Loose ratio"],
  ["seed", "Seed"],
  ["workers", "Workers"],
  ["created_at", "Submitted"],
];

const projectText = (project: ProjectRef | null) => (project ? `${project.client_name} / ${project.name}` : "");

/** "" (everything), "c:<client id>" or "p:<project id>". */
function matchesFilter(project: ProjectRef | null, filter: string): boolean {
  if (!filter) return true;
  const [kind, id] = filter.split(":");
  return Boolean(project) && (kind === "c" ? project!.client_id : project!.id) === Number(id);
}

function jobLabel(job: QueueJob): string {
  return job.dataset || job.checkpoint_name || "this job";
}

function moved(ids: string[], from: number, to: number): string[] {
  const next = [...ids];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}

export function QueuePage() {
  const confirm = useConfirm();
  const toast = useToast();
  const [snapshot, setSnapshot] = useState<QueueSnapshot | null>(null);
  const [error, setError] = useState("");
  const [openId, setOpenId] = useState("");
  const [dragId, setDragId] = useState("");
  const dragging = useRef(false);
  dragging.current = Boolean(dragId);
  const [dropId, setDropId] = useState("");
  const [filter, setFilter] = useState("");
  const [projects, setProjects] = useState<Project[]>([]);
  useEffect(() => {
    api<{ projects: Project[] }>("/api/projects").then((payload) => setProjects(payload.projects)).catch(() => setProjects([]));
  }, []);
  const clients = useMemo(() => {
    const byClient = new Map<number, { name: string; projects: Project[] }>();
    projects.forEach((item) => {
      const entry = byClient.get(item.clientId) ?? { name: item.clientName, projects: [] };
      entry.projects.push(item);
      byClient.set(item.clientId, entry);
    });
    return [...byClient.entries()];
  }, [projects]);

  const latest = useLatest();
  const refresh = useCallback(async () => {
    const ticket = latest.take();
    try {
      const next = await api<QueueSnapshot>("/api/queue");
      if (latest.isLatest(ticket)) { setSnapshot(next); setError(""); }
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(errorMessage(failure));
    }
  }, [latest]);
  usePolling(refresh, 4000);
  // Runs and evaluations added, moved, started or finished by anyone: refresh now (not while a row is being dragged).
  useLive(about(["training", "evaluation"]), () => { if (!dragging.current) void refresh(); }, 150);

  async function change(path: string, body: unknown = {}) {
    try {
      setSnapshot(await api<QueueSnapshot>(path, { method: "POST", body }));
      setError("");
      return true;
    } catch (failure) {
      setError(errorMessage(failure));
      return false;
    }
  }

  async function saveOrder(ids: string[]) {
    try {
      setSnapshot(await api<QueueSnapshot>("/api/queue/reorder", { method: "POST", body: { job_ids: ids } }));
      setError("");
    } catch (failure) {
      // Show the real order again, and keep the reason visible.
      await refresh();
      setError(errorMessage(failure));
    }
  }

  const toggleJob = (job: QueueJob) =>
    change(job.status === "frozen" ? "/api/queue/unfreeze-job" : "/api/queue/freeze-job", { id: job.id });

  async function cancel(job: QueueJob) {
    const label = jobLabel(job);
    const ok = await confirm({
      title: "Remove from queue",
      message: `Remove ${label} from the waiting queue? This does not delete any finished sessions.`,
      confirmLabel: "Remove from queue", danger: true,
    });
    if (!ok) return false;
    if (await change("/api/queue/cancel", { id: job.id })) toast(`Removed ${label} from the queue.`);
    return true;
  }

  const allJobs = snapshot?.jobs ?? [];
  // Reordering needs the whole queue, so it is only offered when nothing is filtered out.
  const jobs = allJobs.filter((job) => matchesFilter(job.project, filter));
  const reorderable = !filter;
  const ids = allJobs.map((job) => job.id);
  const frozen = Boolean(snapshot?.frozen);
  const readiness = snapshot?.readiness;
  const openJob = jobs.find((job) => job.id === openId);
  const active = snapshot?.active;

  return (
    <>
      <PageHeader title="Training queue"
        note="Waiting jobs run one after another when the GPU is free. Drag waiting jobs to change order. Freezing the queue does not stop a run that is already going." />
      <main>
        <section className="card">
          <div className="path-bar">
            <p className="note" id="queue-state">
              {!snapshot ? "Loading queue…" : frozen
                ? "Queue is frozen. Waiting jobs will not start until you resume."
                : "Queue is active. Eligible jobs start when the GPU is ready."}
            </p>
            <button className="secondary" id="queue-freeze" type="button" disabled={!snapshot}
              onClick={() => change(frozen ? "/api/queue/unfreeze" : "/api/queue/freeze")}>
              {frozen ? "Resume queue" : "Freeze queue"}
            </button>
          </div>
          <p className="meta" id="queue-readiness">
            {readiness ? readiness.reason || (readiness.ready ? "GPU is ready." : "Checking GPU…") : ""}
          </p>
          <p className="warn" id="queue-error" role="alert">{error}</p>
          <label htmlFor="queue-filter">Show</label>
          <select id="queue-filter" value={filter} onChange={(event) => setFilter(event.target.value)}>
            <option value="">All clients and projects</option>
            {clients.map(([clientId, entry]) => (
              <optgroup key={clientId} label={entry.name}>
                <option value={`c:${clientId}`}>All projects of {entry.name}</option>
                {entry.projects.map((item) => <option key={item.id} value={`p:${item.id}`}>{entry.name} / {item.name}</option>)}
              </optgroup>
            ))}
          </select>
        </section>

        <section className="card" aria-labelledby="running-heading">
          <h2 id="running-heading">Running</h2>
          <ul className="dataset-list" id="running-list">
            {!active ? <li className="meta">No training is running from this queue.</li>
              : !matchesFilter(active.project, filter) ? <li className="meta">A training of {projectText(active.project) || "another project"} is running.</li> : (
              <li>
                <div className="queue-item locked">
                  <div>
                    <strong>{active.dataset || active.checkpoint_name || "Training"}</strong>{" "}
                    <span className="status running">{active.status || "running"}</span>
                    <br />
                    <span className="meta">{[
                      projectText(active.project),
                      active.checkpoint_name,
                      active.backbone,
                      launcherName(active.created_by) ? `by ${launcherName(active.created_by)}` : "",
                      active.started_at ? `started ${formatDate(active.started_at)}` : "",
                      active.progress?.total ? `${active.progress.iteration || 0} / ${active.progress.total}` : "",
                    ].filter(Boolean).join(" · ")}</span>
                  </div>
                  <div className="actions">
                    <Link className="button-link secondary" to={active.project ? projectPath(active.project.id, "train") : "/"}>
                      Open on Train
                    </Link>
                  </div>
                </div>
              </li>
            )}
          </ul>
        </section>

        <section className="card" aria-labelledby="waiting-heading">
          <h2 id="waiting-heading">Waiting</h2>
          <p className="note">
            {reorderable ? "Drag a row by the handle to reorder. Click the row to inspect the full configuration."
              : `Showing ${jobs.length} of ${allJobs.length} waiting jobs; show all clients and projects to reorder.`}
          </p>
          <ul className="dataset-list queue-list" id="waiting-list">
            {snapshot && !jobs.length && <li className="meta">No waiting jobs{filter ? " for this selection" : ""}.</li>}
            {jobs.map((job, index) => {
              const who = launcherName(job.created_by);
              return (
                <li key={job.id} data-id={job.id} draggable={reorderable}
                  className={[dragId === job.id ? "dragging" : "", dropId === job.id ? "drop-target" : ""].filter(Boolean).join(" ") || undefined}
                  onDragStart={(event) => {
                    setDragId(job.id);
                    event.dataTransfer.effectAllowed = "move";
                    event.dataTransfer.setData("text/plain", job.id);
                  }}
                  onDragEnd={() => { setDragId(""); setDropId(""); }}
                  onDragOver={(event) => { event.preventDefault(); setDropId(job.id); }}
                  onDragLeave={() => setDropId("")}
                  onDrop={(event) => {
                    event.preventDefault();
                    setDropId("");
                    if (!reorderable) return;
                    const source = dragId || event.dataTransfer.getData("text/plain");
                    const from = ids.indexOf(source);
                    if (!source || source === job.id || from < 0) return;
                    void saveOrder(moved(ids, from, index));
                  }}>
                  <div className={`queue-item${job.status === "frozen" ? " is-frozen" : ""}`}>
                    <button type="button" className="drag-handle" data-tip="Drag to reorder" data-tip-hint="Move this run up or down the queue." disabled={!reorderable}
                      aria-label={`Move ${jobLabel(job)} (position ${index + 1} of ${jobs.length}); use the arrow keys`}
                      onKeyDown={(event) => {
                        const to = event.key === "ArrowUp" ? index - 1 : event.key === "ArrowDown" ? index + 1 : -1;
                        if (!reorderable || to < 0 || to >= jobs.length) return;
                        event.preventDefault();
                        void saveOrder(moved(ids, index, to));
                      }}>⋮⋮</button>
                    <button type="button" className="queue-main" onClick={() => setOpenId(job.id)}>
                      <strong>#{index + 1} {job.dataset || job.checkpoint_name || "Job"}</strong>{" "}
                      <span className={`status ${job.status}`}>{job.status === "frozen" ? "Frozen" : "Waiting"}</span>
                      <br />
                      <span className="meta">{[
                        projectText(job.project), job.requested_checkpoint_name || job.checkpoint_name, job.backbone,
                        who ? `by ${who}` : "", job.created_at ? formatDate(job.created_at) : "",
                      ].filter(Boolean).join(" · ")}</span>
                    </button>
                    <div className="queue-actions">
                      <button type="button" className="secondary" onClick={() => toggleJob(job)}>
                        {job.status === "frozen" ? "Unfreeze" : "Freeze"}
                      </button>
                      <button type="button" className="danger" onClick={() => cancel(job)}>Cancel</button>
                    </div>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>

        <Modal id="job-view" open={Boolean(openJob)} onClose={() => setOpenId("")}
          title={openJob ? openJob.dataset || openJob.checkpoint_name || "Queued job" : ""}
          meta={openJob && (
            <span id="job-meta">
              <span className={`status ${openJob.status}`}>{openJob.status === "frozen" ? "Frozen" : "Waiting"}</span>
              {[launcherName(openJob.created_by) ? `by ${launcherName(openJob.created_by)}` : "",
                openJob.created_at ? formatDate(openJob.created_at) : ""].filter(Boolean).map((part) => ` · ${part}`).join("")}
            </span>
          )}>
          {openJob && (
            <>
              <section className="card">
                <h2>Configuration</h2>
                <dl className="detail-grid" id="job-details">
                  <dt>Status</dt>
                  <dd>{openJob.status === "frozen" ? "Frozen — will not start until unfrozen"
                    : "Waiting — eligible to start when the GPU is free"}</dd>
                  {openJob.project && <><dt>Project</dt><dd>{projectText(openJob.project)}</dd></>}
                  {DETAIL_FIELDS.map(([key, label]) => {
                    const value = { ...openJob, ...openJob.config }[key] as unknown;
                    if (value === undefined || value === null || value === "") return null;
                    return [
                      <dt key={`${key}-t`}>{label}</dt>,
                      <dd key={`${key}-d`}>{key === "created_at" ? formatDate(value) : String(value)}</dd>,
                    ];
                  })}
                </dl>
              </section>
              <div className="actions" id="job-actions">
                <button type="button" className="secondary" onClick={() => toggleJob(openJob)}>
                  {openJob.status === "frozen" ? "Unfreeze" : "Freeze"}
                </button>
                <button type="button" className="danger" onClick={async () => {
                  if (await cancel(openJob)) setOpenId("");
                }}>Cancel job</button>
              </div>
            </>
          )}
        </Modal>
      </main>
    </>
  );
}

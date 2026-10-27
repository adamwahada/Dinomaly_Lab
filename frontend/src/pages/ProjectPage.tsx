import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router";

import { api, errorMessage } from "../api/client";
import type { Client, RunHistory } from "../api/types";
import { ArchivedNotice, projectPath, useCurrentProject, useProject } from "../app/project";
import { IconButton } from "../components/Icons";
import { failureHint, LogDialog, type LogTarget } from "../components/LogDialog";
import { PageHeader } from "../components/PageHeader";
import { ProjectModal } from "../components/RecordModals";
import { useToast } from "../components/ToastProvider";
import { formatDate, formatNumber, launcherName } from "../lib/format";
import { useAssetDelete } from "../lib/useAssetDelete";
import { about, useLatest, useLive } from "../app/live";
import { StatusBadge } from "./ClientsPage";
import { statusLabel } from "./SessionsPage";

const TILES = [
  { page: "datasets", label: "Datasets", key: "datasets", note: "folders" },
  { page: "checkpoints", label: "Checkpoints", key: "checkpoints", note: ".pth files" },
  { page: "sessions", label: "Sessions", key: "sessions", note: "experiment folders" },
  { page: "train", label: "Training runs", key: "runs", note: "recorded by the platform" },
] as const;

/** A project's workspace: what it holds, where its files are, and its recent runs. */
export function ProjectPage() {
  const project = useProject();
  const { reload } = useCurrentProject();
  const toast = useToast();
  const [history, setHistory] = useState<RunHistory | null>(null);
  const [historyError, setHistoryError] = useState("");
  const [editing, setEditing] = useState(false);
  const [clients, setClients] = useState<Client[]>([]);
  const [logFor, setLogFor] = useState<LogTarget | null>(null);

  const latest = useLatest();
  const loadHistory = useCallback(async () => {
    const ticket = latest.take();
    try {
      const payload = await api<RunHistory>(`/api/runs?project_id=${project.id}`);
      if (latest.isLatest(ticket)) { setHistory(payload); setHistoryError(""); }
    } catch (error) {
      if (latest.isLatest(ticket)) setHistoryError(errorMessage(error));
    }
  }, [project.id, latest]);
  useEffect(() => { void loadHistory(); }, [loadHistory]);
  useLive(about(["training", "evaluation"], project.id), () => void loadHistory());
  const remove = useAssetDelete(project, loadHistory);
  const finished = (status: string) => !["starting", "running", "stopping", "waiting", "frozen"].includes(status);

  async function setStatus(next: "active" | "archived") {
    try {
      await api(`/api/projects/${project.id}/${next === "archived" ? "archive" : "reactivate"}`, { method: "POST" });
      toast(`${project.name} ${next === "archived" ? "archived" : "reactivated"}`);
      await reload();
    } catch (error) {
      toast(errorMessage(error), { tone: "warn" });
    }
  }

  return (
    <>
      <PageHeader title={project.name}
        note={`Project of ${project.clientName} · created ${formatDate(project.createdAt)}`}>
        <StatusBadge status={project.status} />
        <button type="button" className="secondary" onClick={async () => {
          setClients((await api<{ clients: Client[] }>("/api/clients")).clients);
          setEditing(true);
        }}>Edit</button>
        {project.status === "active"
          ? <button type="button" className="secondary" onClick={() => void setStatus("archived")}>Archive</button>
          : <button type="button" className="secondary" onClick={() => void setStatus("active")}>Reactivate</button>}
        <Link to={projectPath(project.id, "train")} className="button-link">Train</Link>
      </PageHeader>
      <main>
        <ArchivedNotice project={project} />
        {project.description && <section className="card"><p className="pre-line">{project.description}</p></section>}
        <ul className="tile-grid" aria-label="What this project holds">
          {TILES.map((tile) => (
            <li key={tile.key}>
              <Link to={projectPath(project.id, tile.page)} className="tile">
                <strong>{project.counts[tile.key]}</strong>
                <span>{tile.label}</span>
                <small className="meta">{tile.note}</small>
              </Link>
            </li>
          ))}
        </ul>
        <section className="card">
          <h2>Files</h2>
          <p className="meta">Everything this project owns is kept under this folder on the server
            (datasets/, checkpoints/, experiments/):</p>
          <p className="mono">{project.storagePath}</p>
        </section>
        <h2 className="section-title" id="runs-heading">Recent training runs</h2>
        {historyError ? <p className="warn">{historyError}</p>
          : !history ? <p className="meta" role="status">Loading…</p>
            : history.runs.length === 0 ? (
              <section className="card empty-state"><p className="meta">No training run has been started in this project yet.</p></section>
            ) : (
              <ul className="record-grid" id="run-history" aria-labelledby="runs-heading">
                {history.runs.slice(0, 6).map((run) => (
                  <li key={run.id} className="record-card run-card">
                    <div className="record-head">
                      <span className="record-title">{run.checkpoint_name || run.requested_checkpoint_name}</span>
                      <span className={`status ${run.status}`}>{statusLabel(run.status)}</span>
                    </div>
                    <dl className="run-facts">
                      <dt>Dataset</dt><dd>{run.dataset || "–"}</dd>
                      <dt>Backbone</dt><dd>{run.backbone || "–"}</dd>
                      {run.total_iters ? <><dt>Iterations</dt><dd>{run.total_iters}{run.batch_size ? ` · batch ${run.batch_size}` : ""}</dd></> : null}
                      <dt>Launched by</dt><dd>{launcherName(run.created_by) || "–"}</dd>
                    </dl>
                    <Failure status={run.status} error={run.error} />
                    <div className="record-foot">
                      <span className="meta">{formatDate(run.finished_at || run.started_at || run.created_at) || "–"}</span>
                      <span className="record-foot-end">
                      <button type="button" className="secondary small" aria-label={`View the log of ${run.checkpoint_name || run.requested_checkpoint_name}`}
                        data-tip="View log" data-tip-hint="Read what the run wrote: its progress and, if it failed, why."
                        onClick={() => setLogFor({ kind: "run", id: run.id, title: run.checkpoint_name || run.requested_checkpoint_name, status: run.status })}>
                        View log
                      </button>
                      {remove.isAdmin && finished(run.status) && (
                        <IconButton icon="trash" danger label="Delete this run record" tip="Delete run record"
                          hint="Remove this line from the history. The session and checkpoint stay." onClick={() => remove.ask({
                          title: `Delete the record of ${run.checkpoint_name || run.requested_checkpoint_name}?`, path: `runs/${encodeURIComponent(run.id)}`, label: "Run record",
                          message: "Only this entry in the run history is removed. Its session folder and checkpoint stay where they are.",
                        })} />
                      )}
                      </span>
                    </div>
                  </li>
                ))}
              </ul>
            )}

        <h2 className="section-title" id="evaluations-heading">Recent evaluations</h2>
        {historyError ? null
          : !history ? <p className="meta" role="status">Loading…</p>
            : history.evaluations.length === 0 ? (
              <section className="card empty-state"><p className="meta">No evaluation has been run in this project yet.</p></section>
            ) : (
              <ul className="record-grid" id="evaluation-history" aria-labelledby="evaluations-heading">
                {history.evaluations.slice(0, 6).map((evaluation) => {
                  const metrics = evaluation.metrics ?? {};
                  const scores = ([["Sample_AUROC", "Image AUROC"], ["Pixel_AUROC", "Pixel AUROC"], ["Pixel_AUPRO", "AUPRO"]] as const)
                    .filter(([key]) => typeof metrics[key] === "number");
                  return (
                    <li key={evaluation.id} className="record-card run-card">
                      <div className="record-head">
                        <span className="record-title">{evaluation.checkpoint_name}</span>
                        <span className={`status ${evaluation.status}`}>{statusLabel(evaluation.status)}</span>
                      </div>
                      <dl className="run-facts">
                        <dt>Dataset</dt><dd>{evaluation.dataset_path.split("/").pop() || "–"}</dd>
                      </dl>
                      {scores.length > 0 && (
                        <div className="metric-chips">
                          {scores.map(([key, label]) => <span key={key}>{label} <strong>{formatNumber(metrics[key])}</strong></span>)}
                        </div>
                      )}
                      <Failure status={evaluation.status} error={evaluation.error} />
                      <div className="record-foot">
                        <span className="meta">{formatDate(evaluation.started_at) || "–"}</span>
                        <span className="record-foot-end">
                        <button type="button" className="secondary small" aria-label={`View the log of the evaluation of ${evaluation.checkpoint_name}`}
                          data-tip="View log" data-tip-hint="Read what the evaluation wrote: its progress and, if it failed, why."
                          onClick={() => setLogFor({ kind: "evaluation", id: evaluation.id, title: `the evaluation of ${evaluation.checkpoint_name}`, status: evaluation.status })}>
                          View log
                        </button>
                        {remove.isAdmin && finished(evaluation.status) && (
                          <IconButton icon="trash" danger label="Delete this evaluation record" tip="Delete evaluation record"
                            hint="Remove this line from the history. The checkpoint stays." onClick={() => remove.ask({
                            title: `Delete the evaluation of ${evaluation.checkpoint_name}?`, path: `evaluations/${evaluation.id}`, label: "Evaluation record",
                            message: "Only this entry in the history is removed. The checkpoint and its saved result files stay where they are.",
                          })} />
                        )}
                        </span>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
      </main>
      {remove.dialog}
      <LogDialog target={logFor} projectId={project.id} onClose={() => setLogFor(null)} />
      <ProjectModal open={editing} project={project} clients={clients} onClose={() => setEditing(false)}
        onSaved={async (saved) => {
          setEditing(false);
          toast(`Project ${saved.name} saved`);
          await reload();
        }} />
    </>
  );
}

/** Why a run or an evaluation did not finish: the first line of its error and, for usual causes, what to do. */
function Failure({ status, error }: { status: string; error: string | null }) {
  if (!error || (status !== "failed" && status !== "stopped")) return null;
  const hint = failureHint(error);
  return (
    <>
      <p className="run-error" data-tip="Why it stopped" data-tip-hint="The full message is in the log.">{error.split("\n")[0]}</p>
      {hint && <p className="run-hint">{hint}</p>}
    </>
  );
}

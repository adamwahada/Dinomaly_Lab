import { type FormEvent, type ReactNode, useCallback, useEffect, useMemo, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { SessionDetail, SessionRecord, TagsResponse } from "../api/types";
import { scoped, useProject } from "../app/project";
import { Launcher } from "../components/Avatar";
import { Modal } from "../components/Modal";
import { IconButton } from "../components/Icons";
import { usePaging } from "../components/Pager";
import { TableCard } from "../components/TableCard";
import { about, useLatest, useLive } from "../app/live";
import { useAssetDelete } from "../lib/useAssetDelete";
import { PageHeader } from "../components/PageHeader";
import { formatBytes, formatDate, launcherName } from "../lib/format";

const STATUS_LABELS: Record<string, string> = {
  running: "Running", starting: "Starting", stopping: "Stopping", finished: "Finished", failed: "Failed",
  stopped: "Stopped", incomplete: "Incomplete", unfinished: "Unfinished",
};

export function statusLabel(status: string): string {
  return STATUS_LABELS[status] || status || "Unknown";
}

function weightsText(session: SessionDetail): string {
  if (session.checkpoints_page) {
    const duplicate = session.experiment_weights
      ? ` · duplicate in session (${formatBytes(session.experiment_weights_bytes)})` : "";
    return `${session.checkpoint_name || "checkpoint"} · stored in Checkpoints${duplicate}`;
  }
  if (session.experiment_weights) {
    return `${session.checkpoint_name || "weights"} · ${formatBytes(session.experiment_weights_bytes)} · session folder only`;
  }
  return "missing";
}

export function SessionsPage() {
  const project = useProject();
  const [sessions, setSessions] = useState<SessionRecord[] | null>(null);
  const [listError, setListError] = useState("");
  const [openName, setOpenName] = useState("");
  const [detail, setDetail] = useState<SessionDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [tagInput, setTagInput] = useState("");
  const [tagError, setTagError] = useState("");
  const [query, setQuery] = useState("");

  const latest = useLatest();
  const loadList = useCallback(async () => {
    const ticket = latest.take();
    try {
      const payload = await api<{ sessions: SessionRecord[] }>(scoped("/api/sessions", project.id));
      if (latest.isLatest(ticket)) { setSessions(payload.sessions || []); setListError(""); }
    } catch (error) {
      if (latest.isLatest(ticket)) setListError(errorMessage(error));
    }
  }, [project.id, latest]);
  useEffect(() => { void loadList(); }, [loadList]);
  // Runs start, progress and finish (here or from the terminal): reload the list; the open session and its tag form stay.
  useLive(about(["session", "training"], project.id), () => void loadList());
  const remove = useAssetDelete(project, async () => { setOpenName(""); await loadList(); });

  async function open(name: string) {
    setOpenName(name);
    setDetail(null);
    setDetailError("");
    setTagError("");
    try {
      setDetail(await api<SessionDetail>(scoped(`/api/session?name=${encodeURIComponent(name)}`, project.id)));
    } catch (error) {
      setDetailError(errorMessage(error));
    }
  }

  async function saveTags(tags: string[]) {
    if (!detail) return;
    try {
      const payload = await api<TagsResponse>("/api/session/tags", {
        method: "POST", body: { project_id: project.id, name: detail.name, tags },
      });
      const saved = payload.tags || [];
      setDetail({ ...detail, tags: saved });
      setSessions((items) => items?.map((item) => (item.name === detail.name ? { ...item, tags: saved } : item)) ?? items);
      setTagError("");
    } catch (error) {
      setTagError(errorMessage(error));
    }
  }

  async function addTag(event: FormEvent) {
    event.preventDefault();
    if (!detail) return;
    const tag = tagInput.trim();
    if (!tag) return;
    const tags = [...(detail.tags || [])];
    if (!tags.some((item) => item.toLowerCase() === tag.toLowerCase())) tags.push(tag);
    setTagInput("");
    await saveTags(tags);
  }

  const filtered = useMemo(() => {
    const tokens = query.toLowerCase().split(/\s+/).filter(Boolean);
    return (sessions ?? []).filter((session) => {
      const hay = [session.name, session.status, statusLabel(session.status), session.dataset, session.checkpoint_name,
        launcherName(session.created_by), ...(session.tags || [])].join(" ").toLowerCase();
      return tokens.every((token) => hay.includes(token));
    });
  }, [sessions, query]);
  const { slice: pageRows, paging } = usePaging(filtered, query);

  const rows: [string, unknown][] = detail ? [
    ["Dataset", detail.dataset_path],
    ["Backbone", detail.backbone],
    ["Launched by", launcherName(detail.created_by) ? <Launcher person={detail.created_by} /> : ""],
    ["Started", formatDate(detail.created_at)],
    ["Finished", formatDate(detail.finished_at)],
    ["Iterations", detail.total_iters ? `${detail.iteration || 0} / ${detail.total_iters}` : ""],
    ["Final loss", detail.final_loss === undefined || detail.final_loss === null ? "" : Number(detail.final_loss).toFixed(6)],
    ["Image size", detail.image_size],
    ["Crop size", detail.crop_size],
    ["Batch size", detail.batch_size],
    ["Layer grouping", detail.lc],
    ["Checkpoint name", detail.checkpoint_name],
    ["Checkpoint weights", weightsText(detail)],
    ["Experiment folder", detail.experiment_dir],
  ] : [];

  return (
    <>
      <PageHeader title="Training sessions" />
      <main>
        <TableCard id="sessions-card" search={query} onSearch={setQuery} searchLabel="Search sessions"
          searchPlaceholder="Name, dataset, checkpoint, status or tag" paging={paging}>
          {listError ? <p className="table-empty">{listError}</p>
            : sessions === null ? <p className="table-empty">Loading…</p>
              : filtered.length === 0 ? (
                <p className="table-empty">{sessions.length === 0 ? "No training session has been saved in this project yet." : "No session matches this search."}</p>
              ) : (
                <table className="data-table nowrap" id="session-list">
                  <thead><tr><th>Session</th><th>Status</th><th>Dataset</th><th>Checkpoint</th><th>Launched by</th><th>Finished</th><th>Tags</th>{remove.isAdmin && <th />}</tr></thead>
                  <tbody>
                    {pageRows.map((session) => (
                      <tr key={session.name} className="clickable" onClick={() => open(session.name)}>
                        <td className="cell-wrap"><button type="button" className="name-cell" onClick={() => open(session.name)}>{session.name}</button></td>
                        <td><span className={`status ${session.status}`}>{statusLabel(session.status)}</span></td>
                        <td className="muted cell-wrap">{session.dataset || "–"}</td>
                        <td className="muted cell-wrap">{session.checkpoint_name || "–"}</td>
                        <td>{launcherName(session.created_by) ? <Launcher person={session.created_by} /> : <span className="muted">–</span>}</td>
                        <td className="muted">{formatDate(session.finished_at || session.created_at) || "–"}</td>
                        <td>{(session.tags || []).length ? <span className="tags">{session.tags.map((tag) => <span key={tag}>{tag}</span>)}</span> : <span className="muted">–</span>}</td>
                        {remove.isAdmin && (
                          <td className="num" onClick={(event) => event.stopPropagation()}>
                            <IconButton icon="trash" danger label={`Delete session ${session.name}`} tip="Delete session"
                              hint="Remove its folder with the logs and run files. Its checkpoint stays." onClick={() => remove.ask({
                              title: `Delete session ${session.name}?`, path: `sessions/${encodeURIComponent(session.name)}`, label: session.name,
                              message: "Its folder (logs and run files) is removed from the server. The checkpoint it produced, if any, stays on the Checkpoints page. This cannot be undone.",
                            })} />
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
        </TableCard>
        {remove.dialog}

        <Modal id="session-view" open={Boolean(openName)} onClose={() => setOpenName("")}
          title={detail?.name ?? openName} meta={detail ? statusLabel(detail.status) : ""}>
          <p id="session-note">{detailError || (detail ? detail.note : "Loading…")}</p>
          {detail && (
            <>
              <dl className="detail-grid" id="session-details">
                {rows.filter(([, value]) => value !== undefined && value !== null && value !== "").flatMap(([label, value]) => [
                  <dt key={`${label}-t`}>{label}</dt>, <dd key={`${label}-d`}>{typeof value === "object" ? (value as ReactNode) : String(value)}</dd>,
                ])}
              </dl>
              <section className="card" aria-labelledby="tags-heading">
                <h2 id="tags-heading">Tags</h2>
                <div className="tag-list" id="session-tags">
                  {(detail.tags || []).length === 0 ? <span className="meta">No tags yet.</span>
                    : detail.tags.map((tag) => (
                      <span key={tag}>
                        {tag}
                        <button type="button" aria-label={`Remove ${tag}`}
                          onClick={() => saveTags(detail.tags.filter((item) => item !== tag))}>×</button>
                      </span>
                    ))}
                </div>
                <form id="tag-form" className="row" onSubmit={addTag}>
                  <div>
                    <label htmlFor="tag-input">Add tag</label>
                    <input id="tag-input" maxLength={40} placeholder="failed, f1-top, retry" value={tagInput}
                      onChange={(event) => setTagInput(event.target.value)} />
                  </div>
                  <div className="actions" style={{ alignItems: "end" }}>
                    <button type="submit">Add</button>
                  </div>
                </form>
                <p className="warn" id="tag-error" role="alert">{tagError}</p>
              </section>
              <h2>Log</h2>
              <pre id="session-log">{detail.log_tail || "No log was saved."}</pre>
            </>
          )}
        </Modal>
      </main>
    </>
  );
}

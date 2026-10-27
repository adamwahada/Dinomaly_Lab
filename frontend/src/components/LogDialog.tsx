import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { api, errorMessage } from "../api/client";
import { useLatest, useLive } from "../app/live";
import { formatBytes, formatDate } from "../lib/format";
import { copyText } from "../lib/clipboard";
import { usePolling } from "../lib/usePolling";
import { Modal } from "./Modal";
import { useToast } from "./ToastProvider";

/** A training run's or an evaluation's log: its end (the whole file can be copied or downloaded), kept up to date by
 * itself while the job runs, scrolled to the bottom unless you scrolled up to read. Lines about errors stand out. */

export interface LogTarget { kind: "run" | "evaluation"; id: string | number; title: string; status: string }
interface LogPayload { name: string; text: string; size: number; truncated: boolean; modified_at: string }

const BUSY = ["waiting", "starting", "running", "stopping"];
const BAD = /error|exception|traceback|failed|out of memory|killed/i;

/** A plain-language hint for failures that have a usual cause. */
export function failureHint(error: string): string {
  if (/out of memory/i.test(error)) {
    return "The GPU ran out of memory. Train again with a smaller batch size or image/crop size, or a smaller backbone.";
  }
  if (/no space left on device/i.test(error)) return "The server's disk is full. Free some space and try again.";
  return "";
}

export function LogDialog({ target, projectId, onClose }: { target: LogTarget | null; projectId: number; onClose: () => void }) {
  const [log, setLog] = useState<LogPayload | null>(null);
  const [error, setError] = useState("");
  const toast = useToast();
  const view = useRef<HTMLPreElement>(null);
  const stick = useRef(true);
  const latest = useLatest();
  const url = target
    ? `/api/projects/${projectId}/${target.kind === "run" ? "runs" : "evaluations"}/${encodeURIComponent(String(target.id))}/log`
    : "";

  const load = useCallback(async () => {
    if (!url) return;
    const ticket = latest.take();
    try {
      const next = await api<LogPayload>(url);
      if (latest.isLatest(ticket)) { setLog(next); setError(""); }
    } catch (failure) {
      if (latest.isLatest(ticket)) setError(errorMessage(failure));
    }
  }, [url, latest]);
  useEffect(() => { setLog(null); setError(""); stick.current = true; void load(); }, [load]);
  usePolling(() => void load(), 3000, Boolean(target && BUSY.includes(target.status)));
  useLive((event) => Boolean(target) && event.name === String(target?.id)
    && event.type.startsWith(target?.kind === "run" ? "training." : "evaluation."), () => void load());
  useLayoutEffect(() => {
    if (stick.current && view.current) view.current.scrollTop = view.current.scrollHeight;
  }, [log]);

  /** The whole log goes to the clipboard, also when only its end is shown. */
  async function copy() {
    try {
      let text = log?.text ?? "";
      if (log?.truncated) {
        const response = await fetch(`${url}?download=1`, { credentials: "include" });
        if (!response.ok) throw new Error("The full log could not be read.");
        text = await response.text();
      }
      await copyText(text);
      toast("Log copied");
    } catch {
      toast("The log could not be copied. Use Download full log instead.", { tone: "warn" });
    }
  }

  const lines = useMemo(() => (log?.text ?? "").replace(/\n$/, "").split("\n"), [log]);

  return (
    <Modal id="log-dialog" className="modal log-modal" open={Boolean(target)} onClose={onClose}
      title={target ? `Log of ${target.title}` : "Log"}
      meta={log ? `${log.name} · ${formatBytes(log.size)} · updated ${formatDate(log.modified_at)}${log.truncated ? " · showing its end" : ""}` : ""}>
      {error ? <p className="warn" role="alert" id="log-error">{error}</p>
        : !log ? <p className="meta" role="status">Loading…</p>
          : (
            <pre className="log-view" id="log-view" ref={view} tabIndex={0} aria-label="Log"
              onScroll={(event) => {
                const box = event.currentTarget;
                stick.current = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
              }}>
              {lines.map((line, index) => (
                <span key={index} className={BAD.test(line) ? "log-bad" : undefined}>{line}{"\n"}</span>
              ))}
            </pre>
          )}
      <div className="actions">
        {log && !error && (
          <button type="button" className="secondary" id="log-copy" data-tip="Copy log" data-tip-hint="Put the whole log on the clipboard."
            onClick={() => void copy()}>Copy log</button>
        )}
        {url && !error && <a className="button-link secondary" id="log-download" href={`${url}?download=1`} download>Download full log</a>}
        <button type="button" onClick={onClose}>Close</button>
      </div>
    </Modal>
  );
}

import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { api, errorMessage } from "../api/client";
import type { UploadedDataset } from "../api/types";
import { useToast, useToastHost } from "../components/ToastProvider";
import { formatBytes } from "../lib/format";

/** Dataset uploads run here, above every page: closing the upload dialog or moving to another page does not
 * stop them. A card in the bottom-right corner shows the progress, can be closed (the upload goes on) or
 * cancelled, and turns into a success or failure message when the upload ends. */

export interface UploadItem { file: File; path: string }

type Status = "running" | "done" | "failed";
interface Job {
  id: string;
  name: string;
  label: string;
  status: Status;
  files: number;
  done: number;
  loaded: number;
  bytes: number;
  hidden: boolean;
  message: string;
}
interface Control { xhrs: Set<XMLHttpRequest>; cancelled: boolean }
interface BeginArgs { token: string; name: string; projectId: number; label: string; items: UploadItem[] }

interface Uploads {
  /** Start sending the files of an upload that the server has already accepted (`token`). */
  begin: (args: BeginArgs) => void;
  /** Goes up by one each time an upload finished successfully: pages showing datasets reload. */
  version: number;
}

const UploadsContext = createContext<Uploads>({ begin: () => {}, version: 0 });

export function useUploads(): Uploads {
  return useContext(UploadsContext);
}

const CONCURRENCY = 3;
const DONE_VISIBLE_MS = 10_000;

function summarize(dataset: UploadedDataset): string {
  const count = `${dataset.images} image${dataset.images === 1 ? "" : "s"}`;
  if (dataset.state === "ready" && dataset.counts) {
    return `${count}. Ready to train: train ${dataset.counts.train_good} good, test ${dataset.counts.test_good} good and ${dataset.counts.test_bad} anomaly.`;
  }
  if (dataset.state === "needs_split" && dataset.counts) {
    return `${count}. Needs a split: ${dataset.counts.good} good and ${dataset.counts.bad} anomaly.`;
  }
  return `${count}. Not arranged yet: it needs train/good or good and anomaly folders.`;
}

function send(url: string, file: File, onProgress: (loaded: number) => void, control: Control): Promise<void> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    control.xhrs.add(request);
    request.open("POST", url);
    request.withCredentials = true;
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.upload.onprogress = (event) => onProgress(event.loaded);
    request.onload = () => {
      control.xhrs.delete(request);
      if (request.status >= 200 && request.status < 300) { onProgress(file.size); resolve(); return; }
      let message = `Upload failed (${request.status}).`;
      try { message = JSON.parse(request.responseText).error || message; } catch { /* keep the status text */ }
      reject(new Error(request.status === 401 ? "Your sign-in expired. Sign in again and retry." : message));
    };
    request.onerror = () => { control.xhrs.delete(request); reject(new Error("The connection was lost during the upload.")); };
    request.onabort = () => { control.xhrs.delete(request); reject(new Error("Upload cancelled.")); };
    request.send(file);
  });
}

export function UploadProvider({ children }: { children: ReactNode }) {
  const toast = useToast();
  const { element, raise } = useToastHost();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [version, setVersion] = useState(0);
  const controls = useRef(new Map<string, Control>());

  const patch = useCallback((id: string, change: Partial<Job>) => {
    setJobs((items) => items.map((job) => (job.id === id ? { ...job, ...change } : job)));
  }, []);
  const remove = useCallback((id: string) => setJobs((items) => items.filter((job) => job.id !== id)), []);

  const begin = useCallback(({ token, name, projectId, label, items }: BeginArgs) => {
    const control: Control = { xhrs: new Set(), cancelled: false };
    controls.current.set(token, control);
    const bytes = items.reduce((sum, item) => sum + item.file.size, 0);
    setJobs((current) => [...current, { id: token, name, label, status: "running", files: items.length, done: 0, loaded: 0, bytes, hidden: false, message: "" }]);

    const loaded = new Array(items.length).fill(0);
    let done = 0;
    let painted = 0;
    const paint = (force = false) => {
      const now = Date.now();
      if (!force && now - painted < 150) return;
      painted = now;
      patch(token, { done, loaded: loaded.reduce((a: number, b: number) => a + b, 0) });
    };
    const abortAll = () => control.xhrs.forEach((request) => request.abort());

    void (async () => {
      try {
        let next = 0;
        let failure: Error | null = null;
        const base = `/api/datasets/upload/${token}/file?project_id=${projectId}&path=`;
        const worker = async () => {
          while (!failure && !control.cancelled) {
            const index = next++;
            if (index >= items.length) return;
            const { file, path } = items[index];
            try {
              await send(base + encodeURIComponent(path), file, (value) => { loaded[index] = value; paint(); }, control);
              done += 1;
              paint(true);
            } catch (caught) {
              failure = failure ?? (caught as Error);
              abortAll();
            }
          }
        };
        await Promise.all(Array.from({ length: Math.min(CONCURRENCY, items.length) }, worker));
        if (control.cancelled) throw new Error("Upload cancelled.");
        if (failure) throw failure;
        const finished = await api<{ dataset: UploadedDataset }>(`/api/datasets/upload/${token}/finish`, {
          method: "POST", body: { project_id: projectId },
        });
        patch(token, { status: "done", hidden: false, done: items.length, loaded: bytes, message: `${name}: ${summarize(finished.dataset)}` });
        setVersion((value) => value + 1);
        window.setTimeout(() => remove(token), DONE_VISIBLE_MS);
      } catch (caught) {
        await api(`/api/datasets/upload/${token}?project_id=${projectId}`, { method: "DELETE" }).catch(() => undefined);
        if (control.cancelled) {
          remove(token);
          toast(`Upload of ${name} cancelled. Nothing was kept.`);
        } else {
          patch(token, { status: "failed", hidden: false, message: `${name}: ${errorMessage(caught)} Nothing was kept.` });
        }
      } finally {
        controls.current.delete(token);
      }
    })();
  }, [patch, remove, toast]);

  const cancel = useCallback((id: string) => {
    const control = controls.current.get(id);
    if (!control) return;
    control.cancelled = true;
    control.xhrs.forEach((request) => request.abort());
  }, []);
  const dismiss = useCallback((id: string) => {
    setJobs((items) => items.flatMap((job) => {
      if (job.id !== id) return [job];
      return job.status === "running" ? [{ ...job, hidden: true }] : []; // a running upload keeps going, hidden
    }));
  }, []);

  const running = jobs.filter((job) => job.status === "running").length;
  const visible = jobs.filter((job) => !job.hidden);
  useEffect(() => { if (visible.length > 0) raise(); }, [visible.length, raise]);
  useEffect(() => {
    if (running === 0) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [running]);

  const value = useMemo(() => ({ begin, version }), [begin, version]);
  return (
    <UploadsContext.Provider value={value}>
      {children}
      {element && visible.length > 0 && createPortal(
        visible.map((job) => <UploadCard key={job.id} job={job} onCancel={() => cancel(job.id)} onClose={() => dismiss(job.id)} />),
        element,
      )}
    </UploadsContext.Provider>
  );
}

function UploadCard({ job, onCancel, onClose }: { job: Job; onCancel: () => void; onClose: () => void }) {
  const percent = job.bytes ? Math.min(100, Math.round((100 * job.loaded) / job.bytes)) : 0;
  const title = job.status === "running" ? `Uploading ${job.name}`
    : job.status === "done" ? "Upload finished successfully" : "Upload failed";
  return (
    <div className={`upload-card upload-${job.status}`} role="status" data-upload={job.name}>
      <div className="upload-card-head">
        <strong>{title}</strong>
        <button type="button" className="upload-close" aria-label={job.status === "running" ? "Hide (the upload continues)" : "Close"}
          data-tip={job.status === "running" ? "Hide (the upload continues)" : "Close"} onClick={onClose}>×</button>
      </div>
      {job.status === "running" ? (
        <>
          <div className="bar" role="progressbar" aria-label={`Upload of ${job.name}`} aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
            <span style={{ width: `${percent}%` }} />
          </div>
          <p className="meta">{percent}% · {job.done} of {job.files} file(s) · {formatBytes(job.loaded)} of {formatBytes(job.bytes)}</p>
          <p className="meta">{job.label}</p>
          <div className="upload-card-actions"><button type="button" className="secondary small" onClick={onCancel}>Cancel upload</button></div>
        </>
      ) : <p className="upload-message">{job.message}</p>}
    </div>
  );
}

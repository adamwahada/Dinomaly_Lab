import { type DragEvent, useRef, useState } from "react";

import { api, errorMessage } from "../api/client";
import type { Project } from "../api/types";
import { type UploadItem, useUploads } from "../app/uploads";
import { formatBytes } from "../lib/format";
import { Modal } from "./Modal";
import { useToast } from "./ToastProvider";

/** Pick what to upload: drop (or browse for) a zip, images or a whole folder, name the dataset, and go.
 * The upload itself then runs in the background (app/uploads.tsx), so this dialog closes at once and the
 * work continues with a progress card in the corner. The browser only does a courtesy check (types and
 * sizes, the same limits as the server); the server checks every file again. Problems are short toasts. */

const IMAGE_EXT = [".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"];
const MAX_IMAGE = 40 * 1024 * 1024;
const MAX_JSON = 2 * 1024 * 1024;
const MAX_TOTAL = 4 * 1024 ** 3;
const MAX_FILES = 20000;
const JUNK = new Set(["__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"]);
const NAME_OK = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

type Item = UploadItem;
interface Picked { zip: boolean; items: Item[]; skipped: string[]; ignored: number; suggested: string }

const extension = (name: string) => name.slice(name.lastIndexOf(".")).toLowerCase();
const suggestName = (text: string) => text.replace(/\.[^.]*$/, "").replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64);

/** Everything a drop or a picker gave us, as files with their folder paths; `root` is a single dropped folder's name. */
interface Collected { items: Item[]; root: string }

function fromList(files: File[]): Collected {
  return { items: files.map((file) => ({ file, path: file.name })), root: "" };
}

function readEntries(reader: FileSystemDirectoryReader): Promise<FileSystemEntry[]> {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function walk(entry: FileSystemEntry, prefix: string, out: Item[]): Promise<void> {
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject));
    out.push({ file, path: prefix + entry.name });
    return;
  }
  const reader = (entry as FileSystemDirectoryEntry).createReader();
  for (let batch = await readEntries(reader); batch.length; batch = await readEntries(reader)) {
    for (const child of batch) await walk(child, `${prefix}${entry.name}/`, out);
  }
}

/** The entries must be read synchronously from the event; walking them can then take its time. */
async function fromDrop(event: DragEvent): Promise<Collected> {
  const entries = Array.from(event.dataTransfer.items ?? [])
    .map((item) => (item.kind === "file" ? item.webkitGetAsEntry?.() ?? null : null))
    .filter((entry): entry is FileSystemEntry => entry !== null);
  if (entries.length === 0) return fromList(Array.from(event.dataTransfer.files));
  const items: Item[] = [];
  for (const entry of entries) await walk(entry, "", items);
  // One dropped folder is the dataset itself: its name becomes the dataset name, not a folder inside it.
  if (entries.length === 1 && entries[0].isDirectory) {
    const prefix = `${entries[0].name}/`;
    return { items: items.map((item) => ({ ...item, path: item.path.slice(prefix.length) })), root: entries[0].name };
  }
  return { items, root: "" };
}

/** Screen what was chosen. Returns a short message when it cannot be uploaded at all. */
function prepare({ items, root }: Collected): Picked | string {
  const zips = items.filter((item) => extension(item.file.name) === ".zip" && !item.path.includes("/"));
  if (zips.length > 0) {
    if (items.length > 1) return "Add one zip on its own, or images and folders, not both.";
    if (zips[0].file.size > MAX_TOTAL) return `The zip is larger than ${MAX_TOTAL / 1024 ** 3} GB.`;
    return { zip: true, items: zips, skipped: [], ignored: 0, suggested: suggestName(zips[0].file.name) };
  }
  const accepted: Item[] = [];
  const skipped: string[] = [];
  let ignored = 0;
  for (const item of items) {
    const parts = item.path.split("/");
    if (parts.some((part) => JUNK.has(part) || part.startsWith("."))) { ignored += 1; continue; }
    const ext = extension(item.file.name);
    if (IMAGE_EXT.includes(ext)) {
      if (item.file.size > MAX_IMAGE) { skipped.push(`${item.path} (over ${MAX_IMAGE >> 20} MB)`); continue; }
    } else if (ext === ".json") {
      if (item.file.size > MAX_JSON) { skipped.push(`${item.path} (over ${MAX_JSON >> 20} MB)`); continue; }
    } else { skipped.push(`${item.path} (not an image)`); continue; }
    accepted.push(item);
  }
  if (!accepted.some((item) => IMAGE_EXT.includes(extension(item.path)))) return "Not accepted: no images found. Add images, a folder of images, or a zip.";
  if (accepted.length > MAX_FILES) return `An upload is limited to ${MAX_FILES} files.`;
  if (accepted.reduce((sum, item) => sum + item.file.size, 0) > MAX_TOTAL) return `An upload is limited to ${MAX_TOTAL / 1024 ** 3} GB.`;
  return { zip: false, items: accepted, skipped, ignored, suggested: suggestName(root) };
}

export function DatasetUploadDialog({ open, project, onClose }: { open: boolean; project: Project; onClose: () => void }) {
  const toast = useToast();
  const uploads = useUploads();
  const [picked, setPicked] = useState<Picked | null>(null);
  const [name, setName] = useState("");
  const [starting, setStarting] = useState(false);
  const [dragging, setDragging] = useState(false);
  const filesInput = useRef<HTMLInputElement>(null);

  const refuse = (message: string) => toast(message, { tone: "warn", timeout: 7000 });

  function close() {
    setPicked(null); setName(""); setDragging(false);
    onClose();
  }

  function take(collected: Collected) {
    if (starting) return;
    if (collected.items.length === 0) { refuse("Nothing to upload was found."); return; }
    const next = prepare(collected);
    if (typeof next === "string") { refuse(next); return; }
    setPicked(next);
    setName((current) => current.trim() || next.suggested);
  }

  async function onDrop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    try {
      take(await fromDrop(event));
    } catch {
      refuse("That could not be read. Try choosing the files instead.");
    }
  }

  /** The server accepts the name first (so a taken name is reported here), then the upload goes to the background. */
  async function submit() {
    if (!picked) return;
    setStarting(true);
    try {
      const { upload_id: token } = await api<{ upload_id: string }>("/api/datasets/upload", {
        method: "POST", body: { project_id: project.id, name: name.trim() },
      });
      uploads.begin({ token, name: name.trim(), projectId: project.id, label: `${project.clientName} / ${project.name}`, items: picked.items });
      close();
    } catch (caught) {
      refuse(errorMessage(caught));
    } finally {
      setStarting(false);
    }
  }

  const nameProblem = name.trim() && !NAME_OK.test(name.trim()) ? "Use letters, digits, '.', '_' and '-' (up to 64 characters)." : "";
  const totalBytes = picked?.items.reduce((sum, item) => sum + item.file.size, 0) ?? 0;
  const imageCount = picked?.items.filter((item) => IMAGE_EXT.includes(extension(item.path))).length ?? 0;

  return (
    <Modal id="dataset-upload" open={open} onClose={close} title="Upload a dataset"
      meta={`Into ${project.clientName} / ${project.name}`}>
      <div id="upload-drop" role="button" tabIndex={0} aria-label="Drop a zip, images or a folder here, or press Enter to browse"
        className={`dropzone${dragging ? " dragging" : ""}${picked ? " has-files" : ""}`}
        onClick={() => { if (!starting) filesInput.current?.click(); }}
        onKeyDown={(event) => { if ((event.key === "Enter" || event.key === " ") && !starting) { event.preventDefault(); filesInput.current?.click(); } }}
        onDragOver={(event) => { event.preventDefault(); if (!starting) setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => void onDrop(event)}>
        {picked ? (
          <span id="upload-summary">
            <strong>{picked.zip ? picked.items[0].file.name : `${imageCount} image${imageCount === 1 ? "" : "s"}`}</strong>
            {" · "}{formatBytes(totalBytes)}
            {!picked.zip && picked.items.length > imageCount ? ` · ${picked.items.length - imageCount} box file(s)` : ""}
            <span className="dropzone-hint">Drop or click to choose something else</span>
          </span>
        ) : (
          <span>
            <strong>Drop a zip, images or a folder here</strong>
            <span className="dropzone-hint">or click to browse</span>
          </span>
        )}
        <input ref={filesInput} type="file" multiple hidden accept={[".zip", ".json", ...IMAGE_EXT].join(",")}
          onChange={(event) => { take(fromList(Array.from(event.target.files ?? []))); event.target.value = ""; }} />
      </div>

      {picked && picked.skipped.length > 0 && (
        <p className="meta" id="upload-skipped">
          {picked.skipped.length} file(s) will not be uploaded: {picked.skipped.slice(0, 3).join(", ")}{picked.skipped.length > 3 ? "…" : ""}
        </p>
      )}
      {picked && picked.ignored > 0 && <p className="meta">{picked.ignored} system or hidden file(s) ignored.</p>}

      <label htmlFor="upload-name">Dataset name</label>
      <input id="upload-name" type="text" value={name} disabled={starting} autoComplete="off" maxLength={64}
        aria-invalid={Boolean(nameProblem)} onChange={(event) => setName(event.target.value)} />
      {nameProblem && <p className="warn">{nameProblem}</p>}

      <div className="actions">
        <button type="button" className="secondary" onClick={close}>Close</button>
        <button type="button" id="upload-start" disabled={!picked || !name.trim() || Boolean(nameProblem) || starting} onClick={() => void submit()}>
          {starting ? "Starting…" : "Upload"}
        </button>
      </div>
    </Modal>
  );
}

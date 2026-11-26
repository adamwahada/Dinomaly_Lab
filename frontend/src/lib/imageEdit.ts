import { api } from "../api/client";
import type {
  DeleteImagesResult, ImageGroup, ImageHistory, ImageSkip, MoveResult, Project, PurgeResult, RestoreResult, TrashListing,
} from "../api/types";

/** Editing the images of a dataset: move them to another group, delete them into the dataset's deleted box,
 * restore them from it or wipe them for good. Every change is also written to the dataset's history. */

export const GROUP_INFO: Record<ImageGroup, { title: string; text: string }> = {
  "train/good": { title: "train/good", text: "Normal images the model learns from." },
  "test/good": { title: "test/good", text: "Normal images used to evaluate the model." },
  "test/bad": { title: "test/bad", text: "Defect images used to evaluate the model. They have no mask unless one is added." },
};

export const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

const base = (project: Project, dataset: string) => `/api/projects/${project.id}/datasets/${encodeURIComponent(dataset)}`;

export const moveImages = (project: Project, dataset: string, items: string[], to: ImageGroup) =>
  api<MoveResult>(`${base(project, dataset)}/images/move`, { method: "POST", body: { items, to } });

export const deleteImages = (project: Project, dataset: string, items: string[]) =>
  api<DeleteImagesResult>(`${base(project, dataset)}/images/delete`, { method: "POST", body: { items } });

export const loadTrash = (project: Project, dataset: string, signal?: AbortSignal) =>
  api<TrashListing>(`${base(project, dataset)}/trash`, { signal });

export const restoreFromTrash = (project: Project, dataset: string, body: { ids?: string[]; all?: boolean }) =>
  api<RestoreResult>(`${base(project, dataset)}/trash/restore`, { method: "POST", body });

export const purgeTrash = (project: Project, dataset: string, body: { ids?: string[]; all?: boolean }) =>
  api<PurgeResult>(`${base(project, dataset)}/trash/purge`, { method: "POST", body });

export const loadImageHistory = (project: Project, dataset: string, limit: number, offset: number, signal?: AbortSignal) =>
  api<ImageHistory>(`${base(project, dataset)}/images/history?limit=${limit}&offset=${offset}`, { signal });

/** "a.jpg: a file with that name exists; b.jpg: …" (the first few, the rest counted). */
export function skippedText(skipped: ImageSkip[], nameOf: (relative: string) => string): string {
  const shown = skipped.slice(0, 3).map((item) => `${nameOf(item.relative)}: ${item.reason}`).join("; ");
  const more = skipped.length > 3 ? ` (+${skipped.length - 3} more)` : "";
  return `${plural(skipped.length, "image")} skipped. ${shown}${more}`;
}

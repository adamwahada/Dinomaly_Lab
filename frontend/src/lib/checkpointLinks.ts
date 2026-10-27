import { scoped } from "../app/project";

/** Where a checkpoint's weights file is downloaded from (a plain link: the browser streams it to disk). */
export const checkpointDownloadUrl = (projectId: number, name: string) =>
  scoped(`/api/checkpoints/download?name=${encodeURIComponent(name)}`, projectId);

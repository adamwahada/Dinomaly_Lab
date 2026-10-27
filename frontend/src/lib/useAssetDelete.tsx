import { type ReactNode, useState } from "react";

import { api } from "../api/client";
import type { DeleteResult, Project } from "../api/types";
import { useAuth } from "../app/auth";
import { DeleteDialog, type DeleteTarget } from "../components/DeleteDialog";
import { useToast } from "../components/ToastProvider";
import { formatBytes } from "./format";

/** Administrators' deletes inside a project workspace: `ask(...)` opens the red confirmation, the call is made
 * on "Delete", the result is a toast, and `after` reloads the page's list. `isAdmin` says whether to show the buttons
 * at all (the server refuses everybody else anyway). */
export interface AskDelete {
  title: string;
  message: ReactNode;
  /** The path under /api/projects/<id>/ (for example "checkpoints/model.pth"). */
  path: string;
  /** Shown in the toast: "<label> deleted". */
  label: string;
}

export function useAssetDelete(project: Project, after: () => void | Promise<void>) {
  const { user } = useAuth();
  const toast = useToast();
  const [target, setTarget] = useState<DeleteTarget | null>(null);

  const ask = (what: AskDelete) => setTarget({
    title: what.title,
    message: what.message,
    run: async () => {
      const result = await api<DeleteResult>(`/api/projects/${project.id}/${what.path}`, { method: "DELETE" });
      const size = result.files ? ` (${result.files} file${result.files === 1 ? "" : "s"}, ${formatBytes(result.bytes ?? 0)})` : "";
      toast(`${what.label} deleted${size}`);
      await after();
    },
  });
  return { isAdmin: Boolean(user?.isAdmin), ask, dialog: <DeleteDialog target={target} onClose={() => setTarget(null)} /> };
}

import { type ReactNode, useEffect, useState } from "react";

import { errorMessage } from "../api/client";
import { ConfirmModal } from "./ConfirmModal";

/** What a delete needs to ask: the words of the question, an optional exact name to type, and the call to make. */
export interface DeleteTarget {
  title: string;
  message: ReactNode;
  confirmLabel?: string;
  /** When set, the delete button stays off until this exact text is typed (for what cannot be undone and is large). */
  typeToConfirm?: string;
  run: () => Promise<void>;
}

/** The red "are you sure" dialog for administrators' deletes. A refusal from the server (for example "in use
 * by a running training") stays inside the dialog, which stays open. */
export function DeleteDialog({ target, onClose }: { target: DeleteTarget | null; onClose: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const question = target?.title;
  useEffect(() => { setTyped(""); setError(""); setBusy(false); }, [question]);

  async function confirm() {
    if (!target) return;
    setBusy(true);
    setError("");
    try {
      await target.run();
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ConfirmModal open={Boolean(target)} title={target?.title ?? ""} message={target?.message ?? ""}
      confirmLabel={target?.confirmLabel ?? "Delete permanently"} loading={busy} loadingLabel="Deleting…" error={error}
      focusField={Boolean(target?.typeToConfirm)} confirmDisabled={Boolean(target?.typeToConfirm) && typed !== target?.typeToConfirm}
      onCancel={onClose} onConfirm={() => void confirm()}>
      {target?.typeToConfirm ? (
        <div>
          <label htmlFor="delete-confirm">Type <strong>{target.typeToConfirm}</strong> to confirm</label>
          <input id="delete-confirm" type="text" value={typed} autoComplete="off" onChange={(event) => setTyped(event.target.value)} />
        </div>
      ) : undefined}
    </ConfirmModal>
  );
}

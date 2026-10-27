import { type ReactNode, useCallback, useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";

import { Icon, type IconName } from "./Icons";

/** The account dialogs (add user, reset password, delete), as on the YOLO platform.
 * Closing it (Cancel, Escape, a click on the dark overlay) never runs the action;
 * Enter in a field confirms. tone "danger" (red, default) or "primary" (blue). */
export interface ConfirmModalProps {
  open: boolean;
  title: ReactNode;
  message: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  icon?: IconName;
  /** True while the action runs: the confirm button shows a spinner and nothing can be closed. */
  loading?: boolean;
  loadingLabel?: string;
  tone?: "danger" | "primary";
  /** Form fields shown between the message and the buttons. */
  children?: ReactNode;
  /** Keeps the confirm button off until the fields are valid. */
  confirmDisabled?: boolean;
  /** Put the cursor in the first field when it opens instead of on Cancel. */
  focusField?: boolean;
  /** Shown inside the dialog, which stays open, when the action failed. */
  error?: ReactNode;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmModal({
  open, title, message, confirmLabel, cancelLabel = "Cancel", icon = "trash", loading = false,
  loadingLabel = "Working…", tone = "danger", children, confirmDisabled = false, focusField = false, error,
  onConfirm, onCancel,
}: ConfirmModalProps) {
  const titleId = useId();
  const textId = useId();
  const cancelRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const cancelNow = useCallback(() => { if (!loading) onCancel(); }, [loading, onCancel]);

  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement as HTMLElement | null; // focus returns here on close
    const field = focusField ? formRef.current?.querySelector<HTMLElement>(".cm-body input") : null;
    (field ?? cancelRef.current)?.focus();
    return () => { if (opener?.isConnected) opener.focus(); };
  }, [open]); // only when it opens or closes, not when focusField changes

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); cancelNow(); }
      if (event.key === "Tab") { // keep the focus inside the dialog
        const first = cancelRef.current;
        const last = confirmRef.current ?? cancelRef.current;
        if (!first || !last) return;
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        else if (!formRef.current?.contains(document.activeElement)) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, cancelNow]);

  if (!open) return null;
  return createPortal(
    <div className="cm-overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) cancelNow(); }}>
      <form ref={formRef} className={`cm-modal cm-tone-${tone}`} role="dialog" aria-modal="true"
        aria-labelledby={titleId} aria-describedby={textId} noValidate
        onSubmit={(event) => { event.preventDefault(); if (!loading && !confirmDisabled) onConfirm(); }}>
        <div className="cm-icon"><Icon name={icon} size={30} className="" /></div>
        <h2 id={titleId}>{title}</h2>
        <p id={textId}>{message}</p>
        {children && <div className="cm-body">{children}</div>}
        {error && <div className="cm-error" role="alert">{error}</div>}
        <div className="cm-actions">
          <button type="button" className="cm-cancel" ref={cancelRef} onClick={cancelNow} disabled={loading}>
            {cancelLabel}
          </button>
          <button type="submit" className="cm-confirm" ref={confirmRef} disabled={loading || confirmDisabled}
            aria-busy={loading}>
            {loading && <span className="cm-spinner" aria-hidden="true" />}
            {loading ? loadingLabel : confirmLabel}
          </button>
        </div>
      </form>
    </div>,
    document.body,
  );
}

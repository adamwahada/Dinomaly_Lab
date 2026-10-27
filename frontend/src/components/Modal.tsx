import { type ReactNode, useEffect, useRef } from "react";

const CloseIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
);

interface ModalProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  meta?: ReactNode;
  className?: string;
  id?: string;
  onKeyDown?: (event: React.KeyboardEvent<HTMLDialogElement>) => void;
  children: ReactNode;
  bodyClassName?: string | null;
}

/** A native modal <dialog>: Escape, the close button, and a backdrop click close it. */
export function Modal({ open, onClose, title, meta, className = "modal", id, onKeyDown, children,
  bodyClassName = "modal-body" }: ModalProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = `${id ?? "modal"}-title`;

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      dialog.showModal();
      // React does not write autoFocus to the DOM, so move focus in ourselves:
      // the [data-autofocus] element, otherwise the close button.
      (dialog.querySelector<HTMLElement>("[data-autofocus]")
        ?? dialog.querySelector<HTMLElement>(".modal-head .icon-button"))?.focus();
    }
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      id={id}
      className={className}
      aria-labelledby={titleId}
      onClose={() => { if (open) onClose(); }}
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === ref.current) onClose(); }}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault(); // close once, through onClose
          onClose();
          return;
        }
        onKeyDown?.(event);
      }}
    >
      {open && (
        <>
          <div className="modal-head">
            <div>
              <h2 id={titleId}>{title}</h2>
              {meta !== undefined && <p className="meta">{meta}</p>}
            </div>
            <button className="icon-button" type="button" aria-label="Close" onClick={onClose}>
              <CloseIcon />
            </button>
          </div>
          {bodyClassName === null ? children : <div className={bodyClassName}>{children}</div>}
        </>
      )}
    </dialog>
  );
}

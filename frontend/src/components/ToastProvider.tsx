import { createContext, type ReactNode, useCallback, useContext, useEffect, useRef, useState } from "react";

type Tone = "ok" | "warn";
interface Toast {
  id: number;
  message: string;
  tone: Tone;
  shown: boolean;
}
type ShowToast = (message: string, options?: { tone?: Tone; timeout?: number }) => void;

const ToastContext = createContext<ShowToast>(() => {});

export function useToast(): ShowToast {
  return useContext(ToastContext);
}

/** The bottom-right stack itself: other panels (the upload progress cards) render into it with a portal
 * so everything shares one corner; `raise()` puts the stack above a dialog that was opened after it. */
interface ToastHost { element: HTMLElement | null; raise: () => void }
const ToastHostContext = createContext<ToastHost>({ element: null, raise: () => {} });

export function useToastHost(): ToastHost {
  return useContext(ToastHostContext);
}

let nextId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const host = useRef<HTMLDivElement | null>(null);
  const [element, setElement] = useState<HTMLDivElement | null>(null);

  const raise = useCallback(() => {
    const target = host.current as (HTMLDivElement & { showPopover?: () => void; hidePopover?: () => void }) | null;
    if (!target?.showPopover) return;
    try {
      target.hidePopover?.();
      target.showPopover();
    } catch {
      // Without popover support the fixed-position host is still shown, below any open dialog.
    }
  }, []);

  const show = useCallback<ShowToast>((message, { tone = "ok", timeout = 4200 } = {}) => {
    const id = nextId++;
    setToasts((items) => [...items, { id, message, tone, shown: false }]);
    window.setTimeout(() => setToasts((items) => items.map((t) => (t.id === id ? { ...t, shown: false } : t))), timeout);
    window.setTimeout(() => setToasts((items) => items.filter((t) => t.id !== id)), timeout + 220);
  }, []);

  useEffect(() => {
    if (!toasts.some((toast) => !toast.shown)) return;
    const frame = requestAnimationFrame(() => setToasts((items) => items.map((t) => ({ ...t, shown: true }))));
    return () => cancelAnimationFrame(frame);
  }, [toasts]);

  // The host lives in the browser's top layer (popover), so a toast also shows above an open dialog.
  // Showing it again moves it above a dialog that was opened after it.
  useEffect(() => {
    if (toasts.length > 0) raise();
  }, [toasts.length, raise]);

  return (
    <ToastContext.Provider value={show}>
      <ToastHostContext.Provider value={{ element, raise }}>
      {children}
      <div id="toast-host" className="toast-host" aria-live="polite" {...({ popover: "manual" } as object)}
        ref={(node) => { host.current = node; setElement((current) => (current === node ? current : node)); }}>
        {toasts.map((toast) => (
          <div key={toast.id} className={`toast toast-${toast.tone}${toast.shown ? " show" : ""}`} role="status">
            {toast.message}
          </div>
        ))}
      </div>
      </ToastHostContext.Provider>
    </ToastContext.Provider>
  );
}

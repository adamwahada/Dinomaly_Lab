import { createContext, type ReactNode, useCallback, useContext, useRef, useState } from "react";

import { Modal } from "./Modal";

export interface ConfirmOptions {
  title?: string;
  message?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
}
type Confirm = (options: ConfirmOptions) => Promise<boolean>;

const ConfirmContext = createContext<Confirm>(async () => false);

/** `await confirm({...})` resolves true only when the confirm button is pressed. */
export function useConfirm(): Confirm {
  return useContext(ConfirmContext);
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [options, setOptions] = useState<ConfirmOptions | null>(null);
  const resolver = useRef<((value: boolean) => void) | null>(null);

  const confirm = useCallback<Confirm>((next) => new Promise<boolean>((resolve) => {
    resolver.current?.(false);
    resolver.current = resolve;
    setOptions(next);
  }), []);

  const finish = (value: boolean) => {
    resolver.current?.(value);
    resolver.current = null;
    setOptions(null);
  };

  const { title = "Confirm", message = "", confirmLabel = "Confirm", cancelLabel = "Cancel", danger = true } = options ?? {};
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Modal id="confirm-dialog" className="modal confirm-modal" open={options !== null} onClose={() => finish(false)}
        title={title} meta={message}>
        <div className="actions">
          <button className="secondary" type="button" onClick={() => finish(false)}>{cancelLabel}</button>
          <button className={danger ? "danger" : ""} type="button" data-autofocus onClick={() => finish(true)}>
            {confirmLabel}
          </button>
        </div>
      </Modal>
    </ConfirmContext.Provider>
  );
}

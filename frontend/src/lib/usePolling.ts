import { useEffect, useRef } from "react";

/** Run `task` now and every `intervalMs`; the latest `task` is always used. */
export function usePolling(task: (tick: number) => void | Promise<void>, intervalMs: number, enabled = true): void {
  const latest = useRef(task);
  latest.current = task;
  useEffect(() => {
    if (!enabled) return;
    let tick = 0;
    const run = () => {
      tick += 1;
      void latest.current(tick);
    };
    run();
    const timer = window.setInterval(run, intervalMs);
    return () => window.clearInterval(timer);
  }, [intervalMs, enabled]);
}

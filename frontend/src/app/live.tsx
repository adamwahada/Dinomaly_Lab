import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef } from "react";

import { useAuth } from "./auth";

/** Live updates. One stream per browser tab (GET /api/events, server-sent events) says which shared resources
 * changed: `dataset.created`, `checkpoint.ready`, `training.completed`… for the projects this account may see.
 * Pages listen with `useLive` and reload *their own* lists through the API, so what this person selected,
 * filtered, sorted or typed stays as it is. After a lost connection everything is reloaded once ("resync"), and
 * while the stream is down the pages reload every 30 seconds, so nothing goes stale for long. The tabs of one
 * browser share a single stream (see LiveProvider). */

export interface LiveEvent {
  type: string;
  project_id: number | null;
  client_id: number | null;
  name: string | null;
  user_id?: number;
}

type Listener = (event: LiveEvent) => void;

const RESYNC: LiveEvent = { type: "resync", project_id: null, client_id: null, name: null };
const FALLBACK_MS = 30_000;
const RECONNECT_MS = 5_000;

const LiveContext = createContext<{ subscribe: (listener: Listener) => () => void }>({ subscribe: () => () => {} });

/** Message passed between the tabs of one browser. */
type Relay = { kind: "event"; event: LiveEvent } | { kind: "bye" };

/** Open the stream and pass what it says to `emit`; returns the function that closes it. */
function openStream(me: number, emit: (event: LiveEvent) => void, bye: () => void): () => void {
  let source: EventSource | null = null;
  let down = false;
  let stopped = false;
  let retry = 0;
  let fallback = 0;
  const lost = () => {
    down = true;
    if (!fallback) fallback = window.setInterval(() => emit(RESYNC), FALLBACK_MS);
  };
  const connect = () => {
    if (stopped) return;
    const stream = new EventSource("/api/events");
    source = stream;
    stream.addEventListener("open", () => {
      window.clearInterval(fallback);
      fallback = 0;
      if (down) { down = false; emit(RESYNC); }  // back after a break: reload what is shown, once
    });
    stream.addEventListener("change", (message) => {
      const event = JSON.parse((message as MessageEvent).data) as LiveEvent;
      // My own access changed: what I may see is different everywhere.
      emit(event.type === "access.updated" && event.user_id === me ? RESYNC : event);
    });
    stream.addEventListener("resync", () => emit(RESYNC));
    stream.addEventListener("bye", () => {  // the session ended or the account was closed
      stream.close();
      stopped = true;
      bye();
    });
    stream.addEventListener("error", () => {
      lost();
      if (stream.readyState === EventSource.CLOSED && !stopped) {  // the browser gave up (e.g. a 502): try again later
        window.clearTimeout(retry);
        retry = window.setTimeout(connect, RECONNECT_MS);
      }
    });
  };
  connect();
  return () => {
    stopped = true;
    source?.close();
    window.clearTimeout(retry);
    window.clearInterval(fallback);
  };
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const { user, refreshUser } = useAuth();
  const listeners = useRef(new Set<Listener>());
  const me = user?.id;
  const refresh = useRef(refreshUser);
  refresh.current = refreshUser;

  useEffect(() => {
    if (!me || typeof EventSource === "undefined") return;
    const emit = (event: LiveEvent) => listeners.current.forEach((listener) => {
      try { listener(event); } catch { /* one page's trouble is not the others' */ }
    });
    const bye = () => { void refresh.current(); };

    // All tabs of this browser share one stream: a browser keeps only a few connections per site open (six over
    // HTTP/1.1), and a stream per tab would leave none for the pages' own requests. One tab, chosen with a Web
    // Lock, holds the stream and relays what it hears to the others; when it closes, another one takes over.
    const locks = (navigator as Navigator & { locks?: LockManager }).locks;
    if (!locks || typeof BroadcastChannel === "undefined") return openStream(me, emit, bye);

    const name = `dinomaly-live-${me}`;
    const channel = new BroadcastChannel(name);
    channel.onmessage = (message: MessageEvent<Relay>) => {
      if (message.data.kind === "event") emit(message.data.event);
      else bye();
    };
    const abort = new AbortController();
    let release: (() => void) | null = null;
    let disposed = false;
    const lead = (takingOver: boolean) => new Promise<void>((resolve) => {
      if (disposed) { resolve(); return; }
      const close = openStream(me, (event) => { emit(event); channel.postMessage({ kind: "event", event } satisfies Relay); },
        () => { bye(); channel.postMessage({ kind: "bye" } satisfies Relay); });
      if (takingOver) {  // from a tab that closed: something may have been missed in between
        emit(RESYNC);
        channel.postMessage({ kind: "event", event: RESYNC } satisfies Relay);
      }
      release = () => { close(); resolve(); };
    });
    // The first tab leads at once; the others wait their turn (and listen to the leader meanwhile).
    locks.request(name, { ifAvailable: true }, (lock) => {
      if (lock) return lead(false);
      locks.request(name, { signal: abort.signal }, () => lead(true)).catch(() => { /* aborted: this tab is going away */ });
      return undefined;
    }).catch(() => { /* no locks after all: the tab still gets updates from the leader */ });
    return () => {
      disposed = true;
      abort.abort();
      release?.();
      channel.close();
    };
  }, [me]);

  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener);
    return () => { listeners.current.delete(listener); };
  }, []);
  const value = useMemo(() => ({ subscribe }), [subscribe]);
  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

/** Run `onChange` (debounced, so a burst of changes is one reload) when an event `matches`, and on every resync. */
export function useLive(matches: (event: LiveEvent) => boolean, onChange: () => void, delayMs = 300): void {
  const { subscribe } = useContext(LiveContext);
  const latest = useRef({ matches, onChange });
  latest.current = { matches, onChange };
  useEffect(() => {
    let timer = 0;
    const unsubscribe = subscribe((event) => {
      if (event.type !== "resync" && !latest.current.matches(event)) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => latest.current.onChange(), delayMs);
    });
    return () => { unsubscribe(); window.clearTimeout(timer); };
  }, [subscribe, delayMs]);
}

/** Events about these kinds of resources ("dataset", "checkpoint", "training"…), in one project or in any. */
export const about = (kinds: string[], projectId?: number | null) => (event: LiveEvent) =>
  kinds.includes(event.type.split(".")[0]) && (projectId == null || event.project_id === projectId);

/** Only the answer to the latest request is used: a slower, older answer must not overwrite a newer one. */
export function useLatest() {
  const counter = useRef(0);
  return useMemo(() => ({
    take: () => ++counter.current,
    isLatest: (ticket: number) => ticket === counter.current,
  }), []);
}

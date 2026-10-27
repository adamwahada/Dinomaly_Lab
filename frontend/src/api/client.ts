// Same-origin API calls. A 401 sends the browser to the sign-in page; a 403
// PASSWORD_CHANGE_REQUIRED asks the app to show the "choose your password" dialog.

export class ApiError extends Error {
  status: number;
  payload: Record<string, unknown>;

  constructor(message: string, status: number, payload: Record<string, unknown> = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }

  /** The backend's stable reason ("WEAK_PASSWORD", "LAST_ADMIN", ...), or "". */
  get code(): string {
    return typeof this.payload.code === "string" ? this.payload.code : "";
  }
}

type Handler = () => void;

let onUnauthorized: Handler = () => {
  const next = window.location.pathname + window.location.search;
  window.location.replace(`/login?next=${encodeURIComponent(next)}`);
};
let onPasswordChangeRequired: Handler = () => {};

/** Replace what happens on a 401 (the app routes to /login; tests observe it). */
export function setUnauthorizedHandler(handler: Handler): void {
  onUnauthorized = handler;
}

/** Called when the account still has a temporary password (the app reloads the user). */
export function setPasswordChangeRequiredHandler(handler: Handler): void {
  onPasswordChangeRequired = handler;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  /** False where 401 is an answer (sign-in), not an expired session. */
  redirectOn401?: boolean;
}

export async function api<T>(path: string, { method = "GET", body, signal, redirectOn401 = true }: RequestOptions = {}): Promise<T> {
  const init: RequestInit = { method, credentials: "same-origin", signal };
  if (method !== "GET") {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body ?? {});
  }
  const response = await fetch(path, init);
  if (response.status === 401 && redirectOn401 && window.location.pathname !== "/login") {
    onUnauthorized();
    throw new ApiError("Your sign-in expired.", 401);
  }
  let payload: Record<string, unknown> = {};
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  if (!response.ok) {
    const message = typeof payload.error === "string" ? payload.error : "Request failed";
    const error = new ApiError(message, response.status, payload);
    if (error.code === "PASSWORD_CHANGE_REQUIRED") onPasswordChangeRequired();
    throw error;
  }
  return payload as T;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

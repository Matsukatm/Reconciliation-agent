/** Single typed API client. Cookie auth (HttpOnly) + double-submit CSRF header; refreshes once on 401. */

export class ApiError extends Error {
  status: number;
  code: string;
  details?: unknown;
  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function readCookie(name: string, source?: string): string {
  const jar = source ?? (typeof document !== "undefined" ? document.cookie : "");
  const hit = jar.split("; ").find((c) => c.startsWith(name + "="));
  return hit ? decodeURIComponent(hit.slice(name.length + 1)) : "";
}

type Opts = { method?: string; body?: unknown; form?: FormData; query?: Record<string, string | number | boolean | undefined | null> };

export function buildQuery(q?: Opts["query"]): string {
  if (!q) return "";
  const p = new URLSearchParams();
  Object.entries(q).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  });
  const s = p.toString();
  return s ? "?" + s : "";
}

let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null) {
  onUnauthorized = fn;
}

async function raw(path: string, o: Opts): Promise<Response> {
  const method = o.method ?? "GET";
  const headers: Record<string, string> = {};
  let body: BodyInit | undefined;
  if (o.form) body = o.form;
  else if (o.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(o.body);
  }
  if (method !== "GET") headers["X-CSRF-Token"] = readCookie("csrf_token");
  return fetch("/api" + path + buildQuery(o.query), { method, headers, body, credentials: "same-origin" });
}

async function parse(res: Response): Promise<unknown> {
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) return res.json();
  return res;
}

export async function request<T>(path: string, o: Opts = {}): Promise<T> {
  let res = await raw(path, o);
  if (res.status === 401 && !path.startsWith("/auth/")) {
    const r = await raw("/auth/refresh", { method: "POST" });
    if (r.ok) res = await raw(path, o);
    else if (onUnauthorized) onUnauthorized();
  }
  const data = await parse(res);
  if (!res.ok) {
    const e = (data as { error?: { code?: string; message?: string; details?: unknown } })?.error;
    throw new ApiError(res.status, e?.code ?? "error", e?.message ?? `Request failed (${res.status})`, e?.details);
  }
  return data as T;
}

export const api = {
  get: <T,>(path: string, query?: Opts["query"]) => request<T>(path, { query }),
  post: <T,>(path: string, body?: unknown) => request<T>(path, { method: "POST", body: body ?? {} }),
  patch: <T,>(path: string, body?: unknown) => request<T>(path, { method: "PATCH", body: body ?? {} }),
  del: <T,>(path: string) => request<T>(path, { method: "DELETE" }),
  upload: <T,>(path: string, form: FormData) => request<T>(path, { method: "POST", form }),
};

/** Download a file endpoint (CSV/PDF) with the session cookie. */
export async function download(path: string, query: Opts["query"], filename: string): Promise<void> {
  const res = await raw(path, { query });
  if (!res.ok) {
    let msg = `Download failed (${res.status})`;
    try {
      msg = ((await res.json()) as { error?: { message?: string } }).error?.message ?? msg;
    } catch {}
    throw new ApiError(res.status, "download_failed", msg);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

// Transport for the free2z API.
//
// Auth: Knox tokens. The token goes in `Authorization: Token <key>`. A
// password sign-in mints one at `/api/token/password/` (JSON body; the server
// enforces TOTP before any token exists) — see `passwordTokenLogin` below.
//
// CORS: the free2z backend only whitelists a handful of web origins, so the
// Tauri webview's own origin is NOT allowed. On desktop we therefore route
// every request through `@tauri-apps/plugin-http` — a native Rust HTTP client
// that is not subject to browser CORS. In a plain browser we use window.fetch
// (which works from a CORS-allowed origin, or via a dev proxy).

import { API_BASE, MEDIA_BASE } from "../env";
import { isTauri } from "../platform";

import { digitalPurchasesUnavailable, isDigitalPurchaseRequest, DigitalPurchaseUnavailableError } from "../purchases/availability";

const TOKEN_KEY = "zuuli.knox.token";

let inMemoryToken: string | null = null;
let tokenGeneration = 0;
const tokenListeners = new Set<(token: string | null) => void>();

export interface TokenSnapshot {
  token: string | null;
  generation: number;
}

export function getToken(): string | null {
  if (inMemoryToken) return inMemoryToken;
  try {
    inMemoryToken = localStorage.getItem(TOKEN_KEY);
  } catch {
    /* restricted context */
  }
  return inMemoryToken;
}

/** A process-local generation makes A -> B -> A observable even though the
 * final token value matches. Security-sensitive async work must compare both. */
export function getTokenSnapshot(): TokenSnapshot {
  return { token: getToken(), generation: tokenGeneration };
}

export function setToken(token: string | null): void {
  const previous = getToken();
  inMemoryToken = token;
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* ignore */
  }
  if (previous !== token) {
    tokenGeneration += 1;
    // A stale or faulty subscriber must never prevent the remaining security
    // listeners from observing an account transition, nor break logout/login.
    for (const listener of [...tokenListeners]) {
      try {
        listener(token);
      } catch {
        /* listeners are isolated; they must handle their own reporting */
      }
    }
  }
}

/** Observe process-local account transitions without exposing the token to
 * persistent browser state. OAuth transports use this to cancel a flow as
 * soon as its initiating session changes. */
export function onTokenChange(listener: (token: string | null) => void): () => void {
  tokenListeners.add(listener);
  return () => tokenListeners.delete(listener);
}

export function isAuthed(): boolean {
  return !!getToken();
}

/**
 * Prefix a relative `/uploadz/...` media path with the media host.
 *
 * free2z serves uploads as ORIGIN-RELATIVE paths (`/uploadz/public/…`), which
 * only resolve correctly when the page itself is served from free2z. ZUULI's
 * production webview origin is `tauri://localhost` (`http://tauri.localhost` on
 * Windows/Android), where a relative path resolves against the app's own
 * bundled assets and 404s — so every such path must be absolutized here.
 * (In dev `MEDIA_BASE` is "" on purpose: the Vite proxy forwards `/uploadz`,
 * so the path is already same-origin and is returned unchanged.)
 *
 * Anything that is ALREADY absolute is returned untouched — markdown bodies can
 * legitimately contain `https://` hotlinks, `data:` URIs and protocol-relative
 * `//host/x.png` sources, and blindly prefixing those would corrupt them into
 * `https://free2z.cash/data:image/...`.
 */
export function mediaUrl(path: string | null | undefined): string | undefined {
  if (!path) return undefined;
  // Protocol-relative (`//host/x.png`) — already absolute w.r.t. the scheme.
  if (path.startsWith("//")) return path;
  // Any `scheme:` prefix (https:, data:, blob:, …). A relative path can never
  // match: `/` is not in the scheme character class, so `uploadz/a:b.png` and
  // `/uploadz/x.webp` both fall through to the prefixing branch below.
  if (/^[a-z][a-z0-9+.-]*:/i.test(path)) return path;
  return `${MEDIA_BASE}${path.startsWith("/") ? "" : "/"}${path}`;
}

export class ApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

// The native fetch (browser or tauri-plugin-http), resolved lazily once.
type FetchLike = typeof fetch;
let fetchImpl: FetchLike | null = null;
async function getFetch(): Promise<FetchLike> {
  if (fetchImpl) return fetchImpl;
  // `tauri dev` is served by the Vite dev server, whose proxy forwards /api and
  // /uploadz to the backend (same-origin localhost:1423 → backend, no CORS). Use
  // window.fetch there so that proxy is honored. Only production builds (no dev
  // server, absolute API_BASE like https://free2z.cash) need tauri-plugin-http
  // to dodge browser CORS from the webview's own origin.
  const isDev = Boolean(
    (import.meta as unknown as { env?: { DEV?: boolean } }).env?.DEV,
  );
  const useNativeHttp = isTauri() && !isDev;
  if (useNativeHttp) {
    const mod = await import("@tauri-apps/plugin-http");
    fetchImpl = ((input, init) => mod.fetch(input, digitalPurchasesUnavailable() ? { ...init, maxRedirections: 0 } : init)) as FetchLike;
  } else {
    fetchImpl = window.fetch.bind(window);
  }
  return fetchImpl;
}

interface RequestOpts {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Record<string, string | number | boolean | undefined>;
  headers?: Record<string, string>;
  cache?: RequestCache;
  /** Skip the auth header even if a token exists. */
  anonymous?: boolean;
  /** Authenticate this request without publishing a process-wide session. */
  authToken?: string;
  signal?: AbortSignal;
  /** Preserve a browser request during document unload. */
  keepalive?: boolean;
}

function buildUrl(path: string, query?: RequestOpts["query"]): string {
  const abs = path.startsWith("http") ? path : `${API_BASE}${path}`;
  // When API_BASE is "" (dev proxy), `abs` is a same-origin relative path;
  // resolve it against the current origin so URLSearchParams works.
  const base =
    typeof window !== "undefined" ? window.location.origin : "http://localhost";
  const url = new URL(abs, base);
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined) url.searchParams.set(k, String(v));
    }
  }
  return url.toString();
}

/** Core request. Returns parsed JSON (or the raw string for bare responses). */
export async function request<T>(
  path: string,
  opts: RequestOpts = {},
): Promise<T> {
  if (digitalPurchasesUnavailable() && isDigitalPurchaseRequest(buildUrl(path, opts.query), opts.method)) {
    throw new DigitalPurchaseUnavailableError();
  }
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...opts.headers,
  };
  // Multipart bodies (file uploads, e.g. KYC docs) must NOT get a manual
  // Content-Type — the browser/native fetch sets `multipart/form-data;
  // boundary=...` itself. Only JSON bodies get the default header.
  const isFormData =
    typeof FormData !== "undefined" && opts.body instanceof FormData;
  if (opts.body !== undefined && !isFormData && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const token = opts.authToken ?? getToken();
  if (token && !opts.anonymous && !headers["Authorization"]) {
    headers["Authorization"] = `Token ${token}`;
  }

  const doFetch = await getFetch();
  const res = await doFetch(buildUrl(path, opts.query), {
    method: opts.method ?? "GET",
    headers,
    body:
      opts.body === undefined
        ? undefined
        : isFormData
          ? (opts.body as FormData)
          : JSON.stringify(opts.body),
    signal: opts.signal,
    cache: opts.cache,
    keepalive: opts.keepalive,
  });

  const text = await res.text();
  const data = text ? safeJson(text) : undefined;

  if (!res.ok) {
    throw new ApiError(res.status, errorMessage(res.status, data), data);
  }
  return data as T;
}

/** Body of a successful `POST /api/token/password/`. */
export interface PasswordTokenResponse {
  token: string;
  expiry?: string | null;
  username?: string;
}

/**
 * Password sign-in: mint a Knox token without publishing a process-wide
 * session. The server verifies the password AND, for an account with 2FA,
 * the TOTP `otpToken` in the same request; until a valid code is sent it
 * answers 401 `{"code": "otp_required"}` and issues nothing.
 */
export async function passwordTokenLogin(
  username: string,
  password: string,
  otpToken?: string,
): Promise<PasswordTokenResponse> {
  const body: Record<string, string> = { username, password };
  if (otpToken) body.otp_token = otpToken;
  return request<PasswordTokenResponse>("/api/token/password/", {
    method: "POST",
    anonymous: true,
    body,
  });
}

/** The server's machine-readable error `code`, if the failure carried one. */
export function apiErrorCode(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const data = error.body;
  if (data && typeof data === "object") {
    const code = (data as Record<string, unknown>).code;
    if (typeof code === "string") return code;
  }
  return null;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function errorMessage(status: number, data: unknown): string {
  if (data && typeof data === "object") {
    const d = data as Record<string, unknown>;
    if (typeof d.detail === "string") return d.detail;
    if (typeof d.error === "string") return d.error;
  }
  if (typeof data === "string" && data.length < 200) return data;
  if (status === 402) return "Not enough 2Zs.";
  return `Request failed (${status})`;
}

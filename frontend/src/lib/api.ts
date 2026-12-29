// Every call to the backend goes through here.
//
// How login works in the browser:
// - The ACCESS TOKEN (valid 15 minutes) is kept only in this module's memory, never in localStorage, so a script
//   injected into the page can't read it from storage. It is sent as "Authorization: Bearer <token>".
// - The REFRESH TOKEN lives in an HttpOnly cookie that JavaScript can't read at all. The browser sends it only to
//   /api/auth/*. When the page loads, or when a request gets 401 because the access token expired, we call
//   /api/auth/refresh once to get a new access token, then repeat the request.

import type { TokenResponse } from "./types";

let accessToken: string | null = null;
let onSignedOut: () => void = () => {};
let refreshing: Promise<TokenResponse | null> | null = null;

export function setAccessToken(token: string | null) {
  accessToken = token;
}

/** Called when the session can't be renewed any more (the user must sign in again). */
export function whenSignedOut(callback: () => void) {
  onSignedOut = callback;
}

/** The backend's error format: {"error": {"code", "message", "request_id", "fields"?}}. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public requestId?: string,
    public fields?: { field: string; message: string }[],
  ) {
    super(message);
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

interface Options {
  query?: Query;
  body?: unknown;
  form?: FormData;
  retry?: boolean;
}

function withQuery(path: string, query?: Query): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `${path}?${text}` : path;
}

async function toError(response: Response): Promise<ApiError> {
  try {
    const { error } = await response.json();
    return new ApiError(response.status, error.code, error.message, error.request_id, error.fields);
  } catch {
    return new ApiError(response.status, "network_error", "The server could not be reached. Please try again.");
  }
}

/** Asks for a new access token using the refresh cookie. Several callers at once share one request. */
export function refreshSession(): Promise<TokenResponse | null> {
  refreshing ??= fetch("/api/auth/refresh", { method: "POST", credentials: "same-origin" })
    .then(async (response) => {
      if (!response.ok) return null;
      const tokens: TokenResponse = await response.json();
      setAccessToken(tokens.access_token);
      return tokens;
    })
    .catch(() => null)
    .finally(() => {
      refreshing = null;
    });
  return refreshing;
}

async function request<T>(method: string, path: string, options: Options = {}): Promise<T> {
  const headers: Record<string, string> = {};
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  let body: BodyInit | undefined;
  if (options.form) {
    body = options.form; // the browser sets the multipart Content-Type itself
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(withQuery(path, options.query), { method, headers, body, credentials: "same-origin" });
  } catch {
    throw new ApiError(0, "network_error", "The server could not be reached. Is it running?");
  }

  // The access token expired (or was revoked): renew it once and try again.
  if (response.status === 401 && options.retry !== false && !path.startsWith("/api/auth/")) {
    const renewed = await refreshSession();
    if (renewed) return request<T>(method, path, { ...options, retry: false });
    setAccessToken(null);
    onSignedOut();
  }

  if (!response.ok) throw await toError(response);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  get: <T>(path: string, query?: Query) => request<T>("GET", path, { query }),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, { body }),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, { body }),
  upload: <T>(path: string, form: FormData) => request<T>("POST", path, { form }),
};

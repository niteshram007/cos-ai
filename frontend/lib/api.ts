// Same-origin API client. The session lives in an httpOnly cookie set by FastAPI; state-changing
// requests must echo the CSRF token returned by /api/v1/auth/me.

export type Me = {
  id: string;
  email: string;
  display_name: string | null;
  csrf_token: string;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(`API ${status}`);
  }
}

let csrfToken: string | null = null;

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (method !== "GET" && csrfToken) headers.set("X-CSRF-Token", csrfToken);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");

  const res = await fetch(path, { ...init, method, headers, credentials: "same-origin" });
  if (!res.ok) {
    let detail: unknown = null;
    try {
      detail = (await res.json()).detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  async me(): Promise<Me> {
    const me = await request<Me>("/api/v1/auth/me");
    csrfToken = me.csrf_token;
    return me;
  },
  logout: () => request<void>("/api/v1/auth/logout", { method: "POST" }),
  graphDelegated: () => request<Record<string, unknown>>("/api/v1/diagnostics/graph/delegated"),
  graphApp: () => request<Record<string, unknown>>("/api/v1/diagnostics/graph/app"),
  webhookConfig: () => request<Record<string, string>>("/api/v1/diagnostics/webhook"),
};

export const loginUrl = (next = "/") => `/api/v1/auth/login?next=${encodeURIComponent(next)}`;

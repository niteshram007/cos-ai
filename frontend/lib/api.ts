// Same-origin API client. The session lives in an httpOnly cookie set by FastAPI; state-changing
// requests must echo the CSRF token returned by /api/v1/auth/me.

export type Me = {
  id: string;
  email: string;
  display_name: string | null;
  csrf_token: string;
};

export type CalendarEvent = {
  id: string;
  subject: string | null;
  start: string;
  end: string | null;
  is_all_day: boolean | null;
  is_cancelled: boolean | null;
  location: string | null;
  join_url: string | null;
  response: string | null;
  web_link: string | null;
  attendees: { name: string | null; email: string | null }[];
};

export type MailSummary = {
  id: string;
  subject: string | null;
  from: string | null;
  from_email: string | null;
  received: string;
  preview: string | null;
  is_read: boolean | null;
  importance: string | null;
  inference: string | null;
  web_link: string | null;
};

export type SourceStatus = {
  connected: boolean;
  items: number;
  realtime: boolean;
  backfill_complete: boolean;
  last_synced_at: string | null;
  errors: string[];
  cursors: string[];
};

export type Citation = {
  id: string;
  source: string;
  subject: string | null;
  occurred_at: string;
  web_link: string | null;
  author: string | null;
};

export type ChatMessage = {
  role: "user" | "assistant";
  text: string;
  citations: Record<string, Citation>;
};

export type ChatEvent =
  | { type: "conversation"; data: { id: string; title: string } }
  | { type: "text"; data: { text: string } }
  | { type: "tool_start"; data: { name: string } }
  | { type: "tool_end"; data: { name: string } }
  | { type: "done"; data: { citations: Record<string, Citation> } }
  | { type: "error"; data: { message: string } };

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(`API ${status}`);
  }
}

let csrfToken: string | null = null;

function headersFor(method: string, init: RequestInit): Headers {
  const headers = new Headers(init.headers);
  if (method !== "GET" && csrfToken) headers.set("X-CSRF-Token", csrfToken);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  return headers;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const res = await fetch(path, {
    ...init,
    method,
    headers: headersFor(method, init),
    credentials: "same-origin",
  });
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

/** POST and parse a Server-Sent Events response, calling onEvent for each event. */
async function streamEvents(path: string, body: unknown, onEvent: (e: ChatEvent) => void) {
  const init: RequestInit = { method: "POST", body: JSON.stringify(body) };
  const res = await fetch(path, {
    ...init,
    headers: headersFor("POST", init),
    credentials: "same-origin",
  });
  if (!res.ok || !res.body) {
    let detail: unknown = null;
    try {
      detail = (await res.json()).detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const raw = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      let type = "message";
      let data = "";
      for (const line of raw.split("\n")) {
        if (line.startsWith("event: ")) type = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (data) onEvent({ type, data: JSON.parse(data) } as ChatEvent);
    }
  }
}

const browserTz = () => Intl.DateTimeFormat().resolvedOptions().timeZone;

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

  calendarDay: (day?: string) =>
    request<{ date: string; timezone: string; events: CalendarEvent[] }>(
      `/api/v1/calendar/day?tz=${encodeURIComponent(browserTz())}${day ? `&day=${day}` : ""}`,
    ),
  recentMail: (limit = 8) => request<{ messages: MailSummary[] }>(`/api/v1/mail/recent?limit=${limit}`),
  sources: () =>
    request<{ sources: Record<"mail" | "calendar", SourceStatus>; timezone: string }>("/api/v1/sources"),
  connectMicrosoft: () => request<{ status: string }>("/api/v1/sources/microsoft/connect", { method: "POST" }),
  syncNow: (source: "mail" | "calendar") =>
    request<{ status: string }>(`/api/v1/sources/${source}/sync`, { method: "POST" }),
  setTimezone: (timezone: string) =>
    request<{ timezone: string }>("/api/v1/me/preferences", {
      method: "PATCH",
      body: JSON.stringify({ timezone }),
    }),

  conversations: () =>
    request<{ conversations: { id: string; title: string | null; updated_at: string }[] }>(
      "/api/v1/chat/conversations",
    ),
  conversation: (id: string) =>
    request<{ id: string; title: string | null; messages: ChatMessage[] }>(
      `/api/v1/chat/conversations/${id}`,
    ),
  chat: (message: string, conversationId: string | null, onEvent: (e: ChatEvent) => void) =>
    streamEvents("/api/v1/chat", { message, conversation_id: conversationId }, onEvent),

  browserTz,
};

export const loginUrl = (next = "/") => `/api/v1/auth/login?next=${encodeURIComponent(next)}`;

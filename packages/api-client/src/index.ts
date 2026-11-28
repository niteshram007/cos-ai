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
  | { type: "error"; data: { message: string } }
  | { type: "approval"; data: ApprovalCard };

export type ApprovalCard = {
  id: string;
  tool: string;
  summary: string;
  warnings: string[];
  payload: Record<string, unknown>;
};

export type SourceName = "mail" | "calendar" | "teams_chat" | "teams_channel" | "transcript" | "call";

export type Brief = { date: string; content: string; citations: Record<string, Citation>; created_at: string };

export type TriageItem = {
  id: string;
  source: string;
  subject: string | null;
  from: string | null;
  received: string;
  summary: string | null;
  score: number;
  priority: string;
  category: string | null;
  risk_flags: string[];
  web_link: string | null;
};

export type Triage = Record<"needs_reply" | "important" | "fyi" | "low", TriageItem[]>;

export type MeetingSummary = {
  id: string;
  subject: string | null;
  start: string;
  end: string | null;
  is_cancelled: boolean | null;
  is_online: boolean;
  join_url: string | null;
  location: string | null;
  response: string | null;
  web_link: string | null;
  attendees: { name: string | null; email: string | null }[];
  transcript_status: string | null;
  has_prep: boolean;
  has_digest: boolean;
};

export type PrepPack = {
  summary: string;
  suggested_objective: string;
  attendees: { name: string; context: string }[];
  open_items: { description: string; source_id: string | null }[];
  talking_points: string[];
  risks: string[];
  sources?: Record<string, Citation>;
};

export type MeetingDigest = {
  summary: string;
  decisions: { description: string; decided_by: string | null }[];
  action_items: { owner_name: string | null; owner_is_ceo: boolean; description: string; due_date: string | null }[];
  open_questions: string[];
  follow_up_email: { subject: string; body: string };
};

export type MeetingDetail = MeetingSummary & {
  body: string;
  prep: PrepPack | null;
  prep_generated_at: string | null;
  digest: MeetingDigest | null;
  digest_generated_at: string | null;
  transcripts: { id: string; subject: string | null; excerpt: string }[];
  related: (Citation & { snippet: string })[];
};

export type Commitment = {
  id: string;
  direction: "i_owe" | "owed_to_me";
  description: string;
  counterparty: string | null;
  due_date: string | null;
  status: "open" | "done" | "dismissed";
  origin: string;
  confidence: number | null;
  source: { id: string; subject: string | null; web_link: string | null; source: string } | null;
  created_at: string;
};

export type Approval = {
  id: string;
  tool: string;
  summary: string;
  rationale: string | null;
  warnings: string[];
  payload: Record<string, unknown>;
  edited: boolean;
  status: string;
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
  reject_reason: string | null;
  source_item_ids: string[];
};

export type Notification = {
  id: string;
  kind: string;
  title: string;
  body: string | null;
  link: string | null;
  read: boolean;
  created_at: string;
};

export type Preferences = {
  timezone: string;
  brief_time: string | null;
  vip_emails: string[];
  brief_email: boolean;
};

export type TeamsListing = {
  teams: { id: string; name: string | null; channels: { id: string; name: string | null; membership: string | null; opted_in: boolean }[] }[];
};

// --- Phase 6: tasks, devices, live events -----------------------------------------------
export type TaskState =
  | "created"
  | "planning"
  | "ready"
  | "running"
  | "awaiting_approval"
  | "paused"
  | "failed"
  | "retry"
  | "completed"
  | "rejected"
  | "cancelled";

export type TaskAutonomy = "auto" | "ask_plan";

export type TaskPlan = { summary: string; steps: { description: string; tool_hint: string | null }[] };

export type Task = {
  id: string;
  title: string;
  goal: string;
  state: TaskState;
  device_id: string | null;
  autonomy: TaskAutonomy | string;
  plan: TaskPlan | null;
  usage: { steps: number; tokens: number };
  budget: { max_steps: number; max_seconds: number };
  error: string | null;
  result: { summary: string } | null;
  paused_reason: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
};

export type TaskStep = {
  id: string;
  index: number;
  kind: "plan" | "tool" | "message" | "approval";
  tool: string | null;
  state: "pending" | "running" | "done" | "failed" | "awaiting_approval" | "skipped";
  summary: string | null;
  error: string | null;
  approval_id: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type TaskEvent = { id: string; type: string; data: Record<string, unknown>; created_at: string };

export type TaskDetail = Task & { steps: TaskStep[]; events: TaskEvent[] };

export const ACTIVE_TASK_STATES: TaskState[] = [
  "created",
  "planning",
  "ready",
  "running",
  "awaiting_approval",
  "paused",
  "failed",
  "retry",
];

export type DevicePlatform = "macos" | "windows" | "linux" | "android" | "ios" | "wearos";

export type Device = {
  id: string;
  name: string;
  platform: DevicePlatform;
  kind: "desktop" | "mobile" | "watch";
  status: "active" | "revoked";
  online: boolean;
  last_seen_at: string | null;
  app_version: string | null;
  created_at: string;
};

/** Messages pushed on the /api/v1/ws socket. */
export type LiveEvent =
  | { type: "task.updated"; data: Task }
  | { type: "task.event"; data: { task_id: string; event: TaskEvent } }
  | { type: "approval.created"; data: Record<string, unknown> }
  | { type: "notification"; data: Record<string, unknown> }
  | { type: "device.status"; data: { device_id: string; online: boolean } };

/**
 * WebSocket URL for live events. In local development the page is served by Next.js on :3000,
 * whose rewrites don't proxy WebSockets, so connect straight to the API on :8000 (the session
 * cookie is host-scoped, so it is still sent). Everywhere else use the same origin (Nginx
 * proxies the upgrade).
 */
export function liveEventsUrl(loc: { protocol: string; hostname: string; host: string; port: string }): string {
  const scheme = loc.protocol === "https:" ? "wss" : "ws";
  if (loc.port === "3000" && (loc.hostname === "localhost" || loc.hostname === "127.0.0.1")) {
    return `ws://${loc.hostname}:8000/api/v1/ws`;
  }
  return `${scheme}://${loc.host}/api/v1/ws`;
}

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
    request<{ sources: Record<SourceName, SourceStatus>; timezone: string }>("/api/v1/sources"),
  connectMicrosoft: () => request<{ status: string }>("/api/v1/sources/microsoft/connect", { method: "POST" }),
  syncNow: (source: SourceName) =>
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

  // Phase 2
  meetings: (when: "upcoming" | "past", days = 7) =>
    request<{ meetings: MeetingSummary[] }>(`/api/v1/meetings?when=${when}&days=${days}`),
  meeting: (id: string) => request<MeetingDetail>(`/api/v1/meetings/${id}`),
  generatePrep: (id: string) =>
    request<{ prep: PrepPack }>(`/api/v1/meetings/${id}/prep`, { method: "POST" }),
  teamsChannels: () => request<TeamsListing>("/api/v1/teams/channels"),
  optInChannel: (teamId: string, channelId: string, teamName: string, channelName: string) =>
    request<{ status: string }>(`/api/v1/teams/channels/${encodeURIComponent(teamId)}/${encodeURIComponent(channelId)}`, {
      method: "PUT",
      body: JSON.stringify({ team_name: teamName, channel_name: channelName }),
    }),
  optOutChannel: (teamId: string, channelId: string) =>
    request<{ status: string }>(`/api/v1/teams/channels/${encodeURIComponent(teamId)}/${encodeURIComponent(channelId)}`, {
      method: "DELETE",
    }),

  // Phase 3
  latestBrief: () => request<{ brief: Brief | null }>("/api/v1/briefs/latest"),
  generateBrief: () => request<{ brief: Brief }>("/api/v1/briefs/generate", { method: "POST" }),
  triage: (days = 7) => request<Triage>(`/api/v1/inbox/triage?days=${days}`),
  markHandled: (id: string) => request<{ handled: boolean }>(`/api/v1/inbox/${id}/handled`, { method: "POST" }),
  commitments: (status: "open" | "done" | "dismissed" | "all" = "open") =>
    request<Record<"i_owe" | "owed_to_me", Commitment[]>>(`/api/v1/commitments?status=${status}`),
  updateCommitment: (id: string, patch: Partial<Pick<Commitment, "status" | "description" | "due_date">>) =>
    request<{ id: string; status: string }>(`/api/v1/commitments/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  createCommitment: (body: { direction: Commitment["direction"]; description: string; counterparty_name?: string | null; due_date?: string | null }) =>
    request<{ id: string }>("/api/v1/commitments", { method: "POST", body: JSON.stringify(body) }),
  notifications: (unreadOnly = false) =>
    request<{ notifications: Notification[] }>(`/api/v1/notifications?unread_only=${unreadOnly}`),
  markNotificationsRead: () => request<{ updated: number }>("/api/v1/notifications/read", { method: "POST" }),
  preferences: () => request<Preferences>("/api/v1/me/preferences"),
  updatePreferences: (body: Partial<Omit<Preferences, "timezone">> & { timezone?: string }) =>
    request<Preferences>("/api/v1/me/preferences", { method: "PATCH", body: JSON.stringify(body) }),

  // Phase 4
  approvals: (view: "pending" | "history" = "pending") =>
    request<{ approvals: Approval[] }>(`/api/v1/approvals?view=${view}`),
  approve: (id: string, payload?: Record<string, unknown>, remember = false) =>
    request<Approval>(`/api/v1/approvals/${id}/approve`, {
      method: "POST",
      body: JSON.stringify({ payload: payload ?? null, remember }),
    }),
  reject: (id: string, reason?: string) =>
    request<Approval>(`/api/v1/approvals/${id}/reject`, { method: "POST", body: JSON.stringify({ reason: reason || null }) }),
  policy: () => request<{ auto_allow: { tool: string; scope: string }[] }>("/api/v1/policy"),
  deletePolicyRule: (index: number) =>
    request<{ auto_allow: { tool: string; scope: string }[] }>(`/api/v1/policy/rules/${index}`, { method: "DELETE" }),

  // Phase 6
  tasks: (state: "active" | "finished" | "all" = "active") =>
    request<{ tasks: Task[] }>(`/api/v1/tasks?state=${state}`),
  task: (id: string) => request<TaskDetail>(`/api/v1/tasks/${id}`),
  createTask: (body: { goal: string; title?: string; device_id?: string | null; autonomy?: TaskAutonomy }) =>
    request<Task>("/api/v1/tasks", { method: "POST", body: JSON.stringify(body) }),
  taskAction: (id: string, action: "pause" | "resume" | "cancel" | "retry") =>
    request<Task>(`/api/v1/tasks/${id}/${action}`, { method: "POST" }),
  stopAllTasks: () => request<{ paused: number }>("/api/v1/tasks/stop-all", { method: "POST" }),
  devices: () => request<{ devices: Device[] }>("/api/v1/devices"),
  pairingCode: () => request<{ code: string; expires_at: string }>("/api/v1/devices/pairing-codes", { method: "POST" }),
  revokeDevice: (id: string) => request<{ status: string }>(`/api/v1/devices/${id}`, { method: "DELETE" }),

  browserTz,
};

export const loginUrl = (next = "/") => `/api/v1/auth/login?next=${encodeURIComponent(next)}`;

/** Human-readable message for an API failure (FastAPI `detail` may be a string, list or object). */
export function errorText(err: unknown, fallback = "Something went wrong."): string {
  if (!(err instanceof ApiError)) return fallback;
  const d = err.detail;
  if (typeof d === "string") return `${d} (${err.status})`;
  if (Array.isArray(d)) {
    const msgs = d.map((x) => (x && typeof x === "object" && "msg" in x ? String((x as { msg: unknown }).msg) : String(x)));
    return `${msgs.join("; ")} (${err.status})`;
  }
  if (d && typeof d === "object") return `${JSON.stringify(d)} (${err.status})`;
  return `${fallback} (${err.status})`;
}

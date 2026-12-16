// Calls to the local agent runtime go through the Rust shell (`runtime_call`), which adds the
// per-launch bearer secret. The secret never needs to live in this page.
import { invoke } from "@tauri-apps/api/core";

export type Level = "off" | "ask" | "ask_once" | "auto";
export type Risk = "read" | "draft" | "act";

export type Status = {
  paired: boolean;
  device_id: string | null;
  device_name: string | null;
  server_url: string | null;
  connected: boolean;
  halted: boolean;
  computer_control_active: boolean;
  version: string | null;
  platform: string | null;
  /** Meeting recorder state (absent on runtimes older than 0.5.1). */
  recording?: RecordingStatus;
};

export type CatchUpResult = {
  status: "queued" | "working" | "done" | "failed";
  summary?: string | null;
  transcript?: string;
  minutes?: number;
  error?: string;
};

export type RecordingStatus = {
  recording: boolean;
  recording_id?: string;
  title?: string | null;
  started_at?: string;
  elapsed_seconds?: number;
  /** 30-second chunks recorded but not yet uploaded (any recording). */
  pending_chunks: number;
  error: string | null;
};

export type Settings = {
  workspace: string;
  granted_folders: string[];
  autonomy: Record<string, Level>;
  unhinged: boolean;
};

export type ToolSpec = {
  name: string;
  description: string;
  risk_level: Risk;
  floor: boolean;
  autonomy?: Level;
};

export type Activity = {
  id: string;
  ts: string | null;
  tool: string;
  summary: string;
  ok: boolean | null;
  taskId: string | null;
  error: string | null;
  hasThumbnail: boolean;
};

export type PairLink = { code: string; server: string | null };

export class RuntimeError extends Error {
  constructor(
    message: string,
    public status: number | null = null,
    /** Stable error code from the runtime, e.g. "wrong_password", "password_disabled", "mfa_required", "wrong_code". */
    public reason: string | null = null,
  ) {
    super(message);
  }
}

type RawResponse = { status: number; body: unknown };

function detail(body: unknown): string | null {
  if (body && typeof body === "object") {
    const b = body as Record<string, unknown>;
    for (const key of ["detail", "error", "message"]) {
      if (typeof b[key] === "string") return b[key] as string;
    }
  }
  return typeof body === "string" && body ? body : null;
}

async function call<T>(method: "GET" | "POST" | "PUT", path: string, body?: unknown): Promise<T> {
  let res: RawResponse;
  try {
    res = await invoke<RawResponse>("runtime_call", { method, path, body: body ?? null });
  } catch (err) {
    throw new RuntimeError(String(err));
  }
  if (res.status < 200 || res.status >= 300) {
    const reason =
      res.body && typeof res.body === "object" && typeof (res.body as Record<string, unknown>).reason === "string"
        ? ((res.body as Record<string, unknown>).reason as string)
        : null;
    throw new RuntimeError(detail(res.body) ?? `Request failed (${res.status})`, res.status, reason);
  }
  return res.body as T;
}

export type BrowserSignInStatus = {
  state: "idle" | "waiting" | "pairing" | "paired" | "failed";
  message?: string;
};

export const runtime = {
  status: () => call<Status>("GET", "/status"),
  pair: (server_url: string, code: string, device_name: string) =>
    call<unknown>("POST", "/pair", { server_url, code, device_name }),
  /**
   * Email + password sign-in; also pairs this computer. With two-step verification on, the first
   * try fails with reason "mfa_required"; send it again with `code` (6 digits or a recovery code).
   */
  pairPassword: (server_url: string, email: string, password: string, device_name: string, code?: string) =>
    call<unknown>("POST", "/pair-password", { server_url, email, password, device_name, ...(code ? { code } : {}) }),
  /**
   * "Sign in with Microsoft": returns the server's sign-in URL to open in the system browser. The
   * browser comes back to a one-shot listener on this computer; poll `pairBrowserStatus`.
   */
  pairBrowser: (server_url: string, device_name: string) =>
    call<{ url: string }>("POST", "/pair-browser", { server_url, device_name }),
  pairBrowserStatus: () => call<BrowserSignInStatus>("GET", "/pair-browser"),
  pairBrowserCancel: () => call<BrowserSignInStatus>("POST", "/pair-browser/cancel"),
  unpair: () => call<unknown>("POST", "/unpair"),
  settings: () => call<Settings>("GET", "/settings"),
  saveSettings: (s: Settings) => call<Settings>("PUT", "/settings", s),
  tools: async (): Promise<ToolSpec[]> => {
    const body = await call<unknown>("GET", "/tools");
    const list = Array.isArray(body) ? body : ((body as { tools?: unknown[] })?.tools ?? []);
    return list as ToolSpec[];
  },
  activity: async (limit = 50): Promise<Activity[]> => {
    const body = await call<unknown>("GET", `/activity?limit=${limit}`);
    const list = Array.isArray(body)
      ? body
      : ((body as { activity?: unknown[]; items?: unknown[] })?.activity ??
        (body as { items?: unknown[] })?.items ??
        []);
    return (list as Record<string, unknown>[]).map(normaliseActivity);
  },
  recordingStart: (title?: string) =>
    call<RecordingStatus>("POST", "/recording/start", { title: title ?? null }),
  recordingStop: () => call<RecordingStatus>("POST", "/recording/stop"),
  recordingCancel: () => call<RecordingStatus>("POST", "/recording/cancel"),
  /** "Catch me up": the server transcribes and summarises the last few minutes. Poll the job. */
  recordingCatchUp: (minutes = 5) => call<{ job_id: string }>("POST", "/recording/catch-up", { minutes }),
  recordingCatchUpResult: (job: string) =>
    call<CatchUpResult>("GET", `/recording/catch-up?job=${encodeURIComponent(job)}`),
  stop: () => call<unknown>("POST", "/stop"),
  resume: () => call<unknown>("POST", "/resume"),
  thumbnail: (id: string) => invoke<string>("runtime_thumbnail", { id }),
};

function normaliseActivity(a: Record<string, unknown>, index: number): Activity {
  const str = (v: unknown) => (typeof v === "string" ? v : v == null ? null : String(v));
  return {
    id: str(a.id) ?? String(index),
    // The runtime reports `ts` as epoch seconds; accept ISO strings too.
    ts: typeof a.ts === "number" ? new Date(a.ts * 1000).toISOString() : str(a.ts ?? a.created_at ?? a.time),
    tool: str(a.tool) ?? "action",
    summary: str(a.summary ?? a.input_summary ?? a.description) ?? "",
    ok: typeof a.ok === "boolean" ? a.ok : null,
    taskId: str(a.task_id),
    error: str(a.error),
    hasThumbnail: Boolean(a.has_thumbnail ?? a.thumbnail ?? a.screenshot_path),
  };
}

export const shell = {
  pendingPair: () => invoke<PairLink | null>("take_pending_pair"),
  platform: () => invoke<string>("app_platform"),
  /** Opens (or shows) the workspace window: the user's Chief of Staff web app. */
  openWorkspace: () => invoke<void>("open_workspace"),
  /** Hides the agent controls panel (only from the panel inside the workspace window). */
  closeControls: () => invoke<void>("close_controls"),
};

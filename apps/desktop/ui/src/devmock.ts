// Browser preview of the desktop UI: `make desktop-ui-preview`, then open http://127.0.0.1:1420.
// Only in Vite dev mode and only when not running inside Tauri: stands in for the Rust shell and
// the local agent runtime with an in-memory fake, so every local screen can be checked in a
// normal browser without building or installing the app. Production builds drop this code.
//
// URL options: ?state=signin | home | live | stopped | starting (runtime not answering yet)
//              ?server=https://your-server
//              ?panel=1 shows the agent controls panel of the workspace window (view it ~400 px wide)
// Sign-in: password "wrong" fails; password "mfa" asks for a code ("000000" is a wrong code).

type Json = Record<string, unknown>;

function install(): void {
  const params = new URLSearchParams(location.search);
  const server = params.get("server") ?? "https://172.16.5.123";
  const state = params.get("state") ?? "home";
  const status: Json = {
    paired: state !== "signin",
    device_id: "demo-device",
    device_name: "Demo computer",
    server_url: server,
    connected: true,
    halted: state === "stopped",
    computer_control_active: state === "live",
    recording: { recording: false, pending_chunks: 0, error: null },
    version: "dev",
    platform: navigator.platform.toLowerCase().includes("mac") ? "macos" : navigator.platform.toLowerCase().includes("win") ? "windows" : "linux",
  };
  const settings: Json = {
    workspace: "~/Chief of Staff",
    granted_folders: ["~/Documents", "~/Downloads"],
    autonomy: {},
    unhinged: false,
  };
  const tools = [
    ["fs_list", "List files in granted folders", "read", false],
    ["fs_read", "Read a file", "read", false],
    ["browser_read", "Read a web page", "read", false],
    ["fs_write", "Write a file", "draft", false],
    ["doc_create", "Create a document", "draft", false],
    ["document_fetch", "Save a library document to this computer", "draft", false],
    ["fs_move", "Move or rename files", "act", false],
    ["computer", "Control the screen", "act", false],
    ["fs_delete", "Delete files", "act", true],
    ["shell_run", "Run a command", "act", true],
  ].map(([name, description, risk_level, floor]) => ({ name, description, risk_level, floor }));
  const now = Date.now() / 1000;
  const activity = [
    { id: 3, ts: now - 90, tool: "fs_move", summary: "Moved 42 files into Downloads/Documents, Images, Installers", ok: true },
    { id: 2, ts: now - 600, tool: "doc_create", summary: "Created Launch-Checklist.docx", ok: true },
    { id: 1, ts: now - 1500, tool: "fs_delete", summary: "Delete 12 duplicate files", ok: false, error: "Waiting for approval" },
  ];

  const ok = (body: unknown) => ({ status: 200, body });
  const fail = (status: number, detail: string, reason: string) => ({ status, body: { detail, reason } });
  const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));
  let browserPolls = -1;
  let browserServer = server;

  async function runtimeCall(method: string, rawPath: string, body: Json | null) {
    const path = rawPath.split("?")[0];
    await delay(150);
    if (method === "GET" && path === "/status") return ok(status);
    if (method === "GET" && path === "/settings") return ok(settings);
    if (method === "PUT" && path === "/settings") return ok(Object.assign(settings, body ?? {}));
    if (method === "GET" && path === "/tools") return ok({ tools });
    if (method === "GET" && path === "/activity") return ok({ activity });
    if (method === "POST" && path === "/stop") return ok((status.halted = true, { ok: true }));
    if (method === "POST" && path === "/resume") return ok((status.halted = false, { ok: true }));
    if (method === "POST" && path === "/recording/start") {
      const started = Date.now();
      const title = body?.title ?? null;
      const rec = { recording: true, recording_id: "demo-rec", title, started_at: new Date(started).toISOString(), pending_chunks: 0, error: null };
      Object.defineProperty(rec, "elapsed_seconds", { enumerable: true, get: () => Math.floor((Date.now() - started) / 1000) });
      return ok((status.recording = rec));
    }
    if (method === "POST" && path === "/recording/catch-up") return ok({ job_id: "demo-job" });
    if (method === "GET" && path.startsWith("/recording/catch-up"))
      return ok({ status: "done", summary: "- Discussing the Q1 plan\n- Ravi asked you about hiring timelines" });
    if (method === "POST" && (path === "/recording/stop" || path === "/recording/cancel"))
      return ok((status.recording = { recording: false, pending_chunks: 0, error: null }));
    if (method === "POST" && path === "/unpair") return ok((status.paired = false, { ok: true }));
    if (method === "POST" && (path === "/pair-password" || path === "/pair")) {
      await delay(500);
      if (path === "/pair-password" && body?.password === "wrong")
        return fail(400, "wrong email or password", "wrong_password");
      // Password "mfa": two-step verification is on. Code "000000" is wrong; any other works.
      if (path === "/pair-password" && body?.password === "mfa") {
        if (!body.code) return fail(401, "two-step verification code required", "mfa_required");
        if (body.code === "000000") return fail(401, "wrong code", "wrong_code");
      }
      Object.assign(status, { paired: true, server_url: body?.server_url ?? server, device_name: body?.device_name ?? "Demo computer" });
      return ok({ device_id: "demo-device" });
    }
    // "Sign in with Microsoft": the demo browser finishes after a few polls.
    if (method === "POST" && path === "/pair-browser") {
      browserPolls = 0;
      browserServer = String(body?.server_url ?? server);
      return ok({ url: `${browserServer}/api/v1/auth/login?next=%2Flink-desktop` });
    }
    if (method === "POST" && path === "/pair-browser/cancel") return ok({ state: (browserPolls = -1, "idle") });
    if (method === "GET" && path === "/pair-browser") {
      if (browserPolls < 0) return ok({ state: "idle" });
      if (++browserPolls < 3) return ok({ state: "waiting" });
      Object.assign(status, { paired: true, server_url: browserServer, device_name: "Demo computer" });
      return ok({ state: "paired" });
    }
    if (method === "POST" && path === "/workspace-link") return ok({ url: `${server}/app`, server_url: server });
    return fail(404, `demo runtime has no ${method} ${path}`, "error");
  }

  let callbackId = 0;
  (window as unknown as Json).__TAURI_INTERNALS__ = {
    transformCallback: () => ++callbackId,
    unregisterCallback: () => undefined,
    invoke: async (cmd: string, args: Json = {}) => {
      if (cmd === "runtime_call" && state === "starting") throw new Error("runtime not started");
      if (cmd === "runtime_call") return runtimeCall(String(args.method), String(args.path), (args.body as Json) ?? null);
      if (cmd === "app_platform") return status.platform;
      if (cmd === "take_pending_pair") return null;
      if (cmd === "open_workspace") {
        window.open(`${status.server_url}/app`, "_blank", "noopener");
        return null;
      }
      if (cmd === "runtime_thumbnail") return "";
      if (cmd === "close_controls") {
        document.body.style.opacity = "0.3"; // stands in for the shell hiding the panel
        return null;
      }
      if (cmd.startsWith("plugin:event|listen")) return ++callbackId;
      if (cmd.startsWith("plugin:")) return null; // updater, notifications, opener…
      return null;
    },
  };
  (window as unknown as Json).__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => undefined };
  if (params.get("panel")) {
    (window as unknown as Json).__COS_PANEL__ = { route: "home" };
    ((window as unknown as Json).__TAURI_INTERNALS__ as Json).metadata = {
      currentWindow: { label: "workspace" },
      currentWebview: { windowLabel: "workspace", label: "workspace-controls" },
    };
  }

  const badge = document.createElement("div");
  badge.textContent = "Browser preview · demo runtime";
  badge.setAttribute(
    "style",
    "position:fixed;right:12px;bottom:12px;z-index:50;padding:6px 10px;border-radius:999px;font:600 11px system-ui;color:#fcd38a;background:rgb(245 158 11/.12);border:1px solid rgb(245 158 11/.35)",
  );
  document.addEventListener("DOMContentLoaded", () => document.body.append(badge));
  if (document.readyState !== "loading") document.body.append(badge);
}

if (import.meta.env.DEV && !("__TAURI_INTERNALS__" in window)) install();

export {};

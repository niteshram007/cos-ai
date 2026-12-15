import type { Status } from "./api";

export type Route = "home" | "permissions" | "activity" | "about" | "pair";

/** Set by the shell (an initialization script) when this UI is the agent controls panel inside
 * the workspace window, rather than the stand-alone controls window. */
type Panel = { route?: string };

export function panel(): Panel | null {
  return (window as unknown as { __COS_PANEL__?: Panel }).__COS_PANEL__ ?? null;
}

export type View = {
  el: HTMLElement;
  /** Called with every fresh /status poll. */
  update?: (status: Status | null) => void;
  dispose?: () => void;
};

export type Ctx = {
  status: () => Status | null;
  platform: string;
  refresh: () => Promise<void>;
  navigate: (route: Route) => void;
};

/** The kill-switch shortcut, as registered by the Rust shell for each OS. */
export function stopShortcutLabel(platform: string): string {
  if (platform === "macos") return "⌘⇧Esc";
  if (platform === "windows") return "Ctrl+Alt+Esc";
  return "Ctrl+Shift+Esc";
}

export function defaultDeviceName(platform: string): string {
  if (platform === "macos") return "My Mac";
  if (platform === "windows") return "My Windows PC";
  return "My Linux computer";
}

export const LEVEL_LABELS: Record<string, string> = {
  off: "Off",
  ask: "Ask every time",
  ask_once: "Ask once per task",
  auto: "Automatic",
};

/** The always-ask floor (docs/PLATFORM_PLAN.md §4). Shown before enabling Unhinged mode. */
export const FLOOR_CATEGORIES = [
  "Sending or posting anything outside your organisation",
  "Money: purchases, payments, transfers, trades",
  "Typing passwords or one-time codes, changing security settings, installing software, admin/sudo",
  "Deleting files outside the workspace folder, or many files at once",
  "Uploading local files to any website or service",
];

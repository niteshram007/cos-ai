// In-app updates via the Tauri updater plugin. The shell never installs silently: the user
// confirms first. When the build has no updater key/endpoint configured, checks fail quietly.
import { relaunch } from "@tauri-apps/plugin-process";
import { check, type Update } from "@tauri-apps/plugin-updater";

import { confirmDialog, h } from "./dom";

export const UPDATE_INTERVAL_MS = 6 * 60 * 60 * 1000;

let busy = false;

export type CheckResult =
  | { kind: "none" }
  | { kind: "available"; version: string }
  | { kind: "declined"; version: string }
  | { kind: "installed"; version: string }
  | { kind: "busy" }
  | { kind: "error"; message: string };

async function install(update: Update): Promise<void> {
  await update.downloadAndInstall();
  await relaunch();
}

/** Check for an update and, if one exists, ask before installing it. */
export async function checkForUpdates(opts: { quiet: boolean }): Promise<CheckResult> {
  if (busy) return { kind: "busy" };
  busy = true;
  try {
    const update = await check();
    if (!update) return { kind: "none" };
    const ok = await confirmDialog({
      title: `Update to ${update.version}?`,
      body: [
        h("p", {}, `You have ${update.currentVersion}. The app restarts after installing; running agent work on this computer is stopped first.`),
        update.body ? h("pre", { class: "notes" }, update.body) : "",
      ],
      confirmLabel: "Install and restart",
    });
    if (!ok) return { kind: "declined", version: update.version };
    await install(update);
    return { kind: "installed", version: update.version };
  } catch (err) {
    const message = String(err);
    if (!opts.quiet) console.warn("update check failed", message);
    return { kind: "error", message };
  } finally {
    busy = false;
  }
}

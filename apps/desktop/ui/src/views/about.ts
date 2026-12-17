import { getVersion } from "@tauri-apps/api/app";
import { disable, enable, isEnabled } from "@tauri-apps/plugin-autostart";

import { h } from "../dom";
import { stopShortcutLabel, type Ctx, type View } from "../shared";
import { checkForUpdates } from "../updates";

export function aboutView(ctx: Ctx): View {
  const version = h("dd", {}, "…");
  const runtimeVersion = h("dd", {}, ctx.status()?.version ?? "—");
  const updateMsg = h("p", { class: "muted", role: "status" });
  void getVersion().then((v) => (version.textContent = v));

  const checkBtn = h(
    "button",
    {
      class: "btn",
      type: "button",
      onclick: async () => {
        checkBtn.disabled = true;
        updateMsg.textContent = "Checking…";
        const r = await checkForUpdates({ quiet: false });
        checkBtn.disabled = false;
        updateMsg.textContent =
          r.kind === "none" ? "You have the latest version."
          : r.kind === "declined" ? `Version ${r.version} is available. Install it from here when you're ready.`
          : r.kind === "installed" ? `Installed ${r.version}. Restarting…`
          : r.kind === "busy" ? "Already checking."
          : r.kind === "error" ? "Updates aren't available for this build (or the update server is unreachable)."
          : "";
      },
    },
    "Check for updates",
  );

  const autostart = h("input", { type: "checkbox", id: "autostart", role: "switch" });
  void isEnabled().then((on) => (autostart.checked = on)).catch(() => (autostart.disabled = true));
  autostart.addEventListener("change", async () => {
    try {
      await (autostart.checked ? enable() : disable());
    } catch {
      autostart.checked = !autostart.checked;
    }
  });

  return {
    el: h(
      "section",
      { class: "view", "aria-labelledby": "about-title" },
      h("h1", { id: "about-title" }, "About"),
      h(
        "div",
        { class: "card" },
        h(
          "dl",
          { class: "facts" },
          h("dt", {}, "App version"), version,
          h("dt", {}, "Background service"), runtimeVersion,
          h("dt", {}, "Stop shortcut"), h("dd", {}, stopShortcutLabel(ctx.platform)),
        ),
        checkBtn,
        updateMsg,
      ),
      h(
        "div",
        { class: "card" },
        h("div", { class: "switch-row" }, autostart, h("label", { for: "autostart" }, "Start Chief of Staff when I log in")),
        h("p", { class: "hint" }, "Off by default. When off, meeting recording and the assistant work only while the app is open."),
      ),
    ),
    update: (s) => (runtimeVersion.textContent = s?.version ?? "—"),
  };
}

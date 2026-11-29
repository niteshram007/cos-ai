import { runtime, shell, type Status } from "../api";
import { confirmDialog, h, orb, setOrbState } from "../dom";
import { stopShortcutLabel, type Ctx, type View } from "../shared";

export function homeView(ctx: Ctx): View {
  const dot = h("span", { class: "dot", "aria-hidden": "true" });
  const connection = h("span", {}, "");
  const device = h("p", { class: "muted" });
  const haltedBanner = h(
    "div",
    { class: "banner banner-warn", role: "status", hidden: true },
    h("strong", {}, "Agent stopped. "),
    "Nothing runs on this computer until you resume.",
    h(
      "button",
      {
        class: "btn",
        type: "button",
        onclick: async () => {
          await runtime.resume().catch(() => undefined);
          await ctx.refresh();
        },
      },
      "Resume agent",
    ),
  );
  const driving = h(
    "div",
    { class: "banner banner-danger", role: "status", hidden: true },
    h("strong", {}, "The agent is controlling your computer. "),
    `Press ${stopShortcutLabel(ctx.platform)} or the button below to stop it.`,
  );
  const message = h("p", { class: "muted", role: "status" });
  const presence = orb(112);

  const stop = h(
    "button",
    {
      class: "btn btn-stop",
      type: "button",
      onclick: async () => {
        stop.disabled = true;
        try {
          await runtime.stop();
          message.textContent = "Stopped. All running work on this computer was abandoned.";
        } catch (err) {
          message.textContent = `Could not reach the runtime: ${String(err)}`;
        } finally {
          stop.disabled = false;
          await ctx.refresh();
        }
      },
    },
    "Stop agent",
  );

  const workspaceMessage = h("p", { class: "error", role: "alert", hidden: true });
  const openWorkspace = h(
    "button",
    {
      class: "btn btn-primary btn-wide",
      type: "button",
      onclick: async () => {
        openWorkspace.disabled = true;
        workspaceMessage.hidden = true;
        try {
          await shell.openWorkspace();
        } catch (err) {
          workspaceMessage.textContent = `Couldn't open your workspace: ${err instanceof Error ? err.message : String(err)}`;
          workspaceMessage.hidden = false;
        } finally {
          openWorkspace.disabled = false;
        }
      },
    },
    "Open workspace",
  );

  const unpair = h(
    "button",
    {
      class: "btn btn-link",
      type: "button",
      onclick: async () => {
        const ok = await confirmDialog({
          title: "Unpair this computer?",
          body: ["The agent will no longer be able to run tasks here until you pair again."],
          confirmLabel: "Unpair",
          danger: true,
        });
        if (!ok) return;
        await runtime.unpair().catch((e) => (message.textContent = String(e)));
        await ctx.refresh();
        ctx.navigate("pair");
      },
    },
    "Unpair",
  );

  const update = (s: Status | null) => {
    const connected = Boolean(s?.connected);
    dot.className = `dot ${connected ? "dot-on" : "dot-off"}`;
    connection.textContent = connected ? "Connected to COS AI" : "Not connected — retrying";
    device.textContent = s?.device_name
      ? `${s.device_name} · ${s.server_url ?? ""}`
      : "";
    haltedBanner.hidden = !s?.halted;
    driving.hidden = !s?.computer_control_active;
    setOrbState(presence, s?.halted ? "stopped" : s?.computer_control_active ? "live" : connected ? "idle" : "offline");
  };
  update(ctx.status());

  return {
    el: h(
      "section",
      { class: "view", "aria-labelledby": "home-title" },
      h(
        "div",
        { class: "hero" },
        presence,
        h("h1", { id: "home-title" }, "COS AI"),
        h("p", { class: "status-line" }, dot, connection),
        device,
      ),
      driving,
      haltedBanner,
      h(
        "div",
        { class: "workspace-cta" },
        openWorkspace,
        h("p", { class: "hint" }, "Command, Memory, Tasks and your documents, in their own window."),
        workspaceMessage,
      ),
      h(
        "div",
        { class: "card stop-card" },
        stop,
        h("p", { class: "hint" }, `Shortcut: ${stopShortcutLabel(ctx.platform)} · also in the tray menu`),
        message,
      ),
      h("div", { class: "row" }, unpair),
    ),
    update,
  };
}

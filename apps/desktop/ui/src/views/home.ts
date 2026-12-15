import { runtime, shell, type RecordingStatus, type Status } from "../api";
import { confirmDialog, h, orb, setOrbState } from "../dom";
import { panel, stopShortcutLabel, type Ctx, type View } from "../shared";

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

  // --- meeting recording -------------------------------------------------------------
  const recTitle = h("input", {
    type: "text",
    maxlength: 200,
    placeholder: "Meeting name (optional)",
    "aria-label": "Meeting name",
  });
  const recState = h("p", { class: "muted", role: "status" });
  const recError = h("p", { class: "error", role: "alert", hidden: true });
  const recAction = async (fn: () => Promise<unknown>) => {
    recStart.disabled = recStop.disabled = recDiscard.disabled = true;
    recError.hidden = true;
    try {
      await fn();
    } catch (err) {
      recError.textContent = err instanceof Error ? err.message : String(err);
      recError.hidden = false;
    } finally {
      recStart.disabled = recStop.disabled = recDiscard.disabled = false;
      await ctx.refresh();
    }
  };
  const recStart = h(
    "button",
    {
      class: "btn btn-primary",
      type: "button",
      onclick: () =>
        recAction(async () => {
          await runtime.recordingStart(recTitle.value.trim() || undefined);
          recTitle.value = "";
        }),
    },
    "Record meeting",
  );
  const recStop = h(
    "button",
    { class: "btn btn-primary", type: "button", hidden: true, onclick: () => recAction(runtime.recordingStop) },
    "Stop and save",
  );
  const recDiscard = h(
    "button",
    {
      class: "btn btn-link",
      type: "button",
      hidden: true,
      onclick: async () => {
        const ok = await confirmDialog({
          title: "Discard this recording?",
          body: ["The audio recorded so far is deleted here and on the server."],
          confirmLabel: "Discard",
          danger: true,
        });
        if (ok) await recAction(runtime.recordingCancel);
      },
    },
    "Discard",
  );
  // "Catch me up": summary of the last 5 minutes, done on the server; polled until ready.
  const catchUpOut = h("div", { class: "catch-up", role: "status", hidden: true });
  const recCatchUp = h(
    "button",
    {
      class: "btn",
      type: "button",
      hidden: true,
      onclick: async () => {
        recCatchUp.disabled = true;
        catchUpOut.hidden = false;
        catchUpOut.textContent = "Listening back over the last 5 minutes…";
        try {
          const { job_id } = await runtime.recordingCatchUp(5);
          const started = Date.now();
          for (;;) {
            await new Promise((r) => window.setTimeout(r, 3000));
            const r = await runtime.recordingCatchUpResult(job_id);
            if (r.status === "done") {
              catchUpOut.textContent = r.summary || r.transcript || "Nothing was said in the last few minutes.";
              break;
            }
            if (r.status === "failed") throw new Error(r.error || "it didn't work");
            if (Date.now() - started > 5 * 60_000) throw new Error("the server is busy; try again in a minute");
          }
        } catch (err) {
          catchUpOut.textContent = `Couldn't catch you up: ${err instanceof Error ? err.message : String(err)}`;
        } finally {
          recCatchUp.disabled = false;
        }
      },
    },
    "Catch me up",
  );
  const clock = (seconds: number) => {
    const m = Math.floor(seconds / 60);
    const hh = Math.floor(m / 60);
    const pad = (n: number) => String(n).padStart(2, "0");
    return hh ? `${hh}:${pad(m % 60)}:${pad(seconds % 60)}` : `${pad(m)}:${pad(seconds % 60)}`;
  };
  const updateRecording = (r: RecordingStatus | undefined, paired: boolean) => {
    const active = Boolean(r?.recording);
    recStart.hidden = active;
    recTitle.hidden = active;
    recStop.hidden = recDiscard.hidden = recCatchUp.hidden = !active;
    if (!active) catchUpOut.hidden = true;
    recStart.disabled = !paired || !r;
    if (!r) {
      recState.textContent = "Update the app to record meetings.";
    } else if (active) {
      recState.textContent = `Recording${r.title ? ` “${r.title}”` : ""} · ${clock(r.elapsed_seconds ?? 0)}`;
    } else if (r.pending_chunks > 0) {
      recState.textContent = `Uploading the last recording (${r.pending_chunks} part${r.pending_chunks === 1 ? "" : "s"} left)…`;
    } else {
      recState.textContent = "Records your microphone and the meeting audio. No bot joins the call.";
    }
    if (r?.error) recState.textContent += ` · ${r.error}`;
  };
  const recordCard = h(
    "div",
    { class: "card record-card", "aria-labelledby": "record-title" },
    h("h2", { id: "record-title" }, "Meeting notes"),
    recState,
    h("div", { class: "row" }, recTitle, recStart, recStop, recCatchUp, recDiscard),
    catchUpOut,
    h(
      "p",
      { class: "hint" },
      "Tell everyone on the call that you are recording. The transcript and notes appear in your workspace under Meetings.",
    ),
    recError,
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
    updateRecording(s?.recording, Boolean(s?.paired));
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
      // Inside the workspace window, the workspace is already open beside this panel.
      panel()
        ? null
        : h(
            "div",
            { class: "workspace-cta" },
            openWorkspace,
            h("p", { class: "hint" }, "Command, Memory, Tasks and your documents, in their own window."),
            workspaceMessage,
          ),
      recordCard,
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

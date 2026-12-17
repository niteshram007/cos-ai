import { openUrl } from "@tauri-apps/plugin-opener";

import { runtime, shell } from "../api";
import { clear, h, orb } from "../dom";
import { defaultDeviceName, type Ctx, type View } from "../shared";

/**
 * Sign-in is with Microsoft only: the server's sign-in opens in the system browser, which hands
 * a one-time pairing code back to this computer (see cos_runtime/browser_signin.py).
 * "signin": the form. "browser": waiting for the browser to come back.
 */
type Mode = "signin" | "browser";

export function pairView(ctx: Ctx): View {
  const status = ctx.status();
  let mode: Mode = "signin";

  const server = h("input", {
    id: "server",
    type: "url",
    required: true,
    placeholder: "https://cos.yourcompany.com",
    // Builds made with scripts/build_desktop.sh <server> start with that server filled in.
    value: status?.server_url || (import.meta.env.VITE_DEFAULT_SERVER as string | undefined) || "",
    autocomplete: "url",
  });
  const name = h("input", {
    id: "name",
    required: true,
    maxlength: 128,
    value: status?.device_name ?? defaultDeviceName(ctx.platform),
  });
  const error = h("p", { class: "error", role: "alert", hidden: true });
  const title = h("h1", { id: "pair-title" });
  const lead = h("p", { class: "lead" });
  const fields = h("div", { class: "form" });

  const msLogo = h("span", { class: "ms-logo", "aria-hidden": "true" }, h("span"), h("span"), h("span"), h("span"));
  const microsoft = h("button", { class: "btn btn-microsoft", type: "submit" }, msLogo, "Sign in with Microsoft");
  const cancel = h("button", { class: "btn-link form-switch", type: "button", onclick: () => void cancelBrowser() }, "Cancel");
  const reopen = h("button", { class: "btn-link", type: "button", onclick: () => void openBrowser() }, "Open the browser again");
  let browserUrl = "";
  let poll: number | undefined;
  let checking = false;
  let finished = false;

  const showError = (message: string) => {
    clear(error);
    error.append(message);
    error.hidden = false;
  };

  const stopPolling = () => {
    if (poll !== undefined) window.clearInterval(poll);
    poll = undefined;
  };

  async function openBrowser() {
    try {
      await openUrl(browserUrl);
    } catch (err) {
      showError(`Couldn't open your browser. Open this address in it: ${browserUrl} (${err instanceof Error ? err.message : String(err)})`);
    }
  }

  async function signedIn() {
    finished = true;
    await ctx.refresh();
    ctx.navigate("home");
    // Signed in: show the workspace (Home has "Open workspace" if this fails).
    void shell.openWorkspace().catch(() => undefined);
  }

  async function startMicrosoft(e: Event) {
    e.preventDefault();
    if (mode !== "signin" || microsoft.disabled) return;
    error.hidden = true;
    const serverUrl = server.value.trim().replace(/\/+$/, "");
    const local = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(serverUrl);
    if (!serverUrl.startsWith("https://") && !local) {
      showError("The server address must start with https://");
      server.focus();
      return;
    }
    const deviceName = name.value.trim() || defaultDeviceName(ctx.platform);
    microsoft.disabled = true;
    try {
      browserUrl = (await runtime.pairBrowser(serverUrl, deviceName)).url;
    } catch (err) {
      showError(err instanceof Error ? err.message : String(err));
      return;
    } finally {
      microsoft.disabled = false;
    }
    setMode("browser");
    await openBrowser();
    stopPolling();
    poll = window.setInterval(() => void checkBrowser(), 1500);
  }

  async function checkBrowser() {
    if (checking) return;
    checking = true;
    try {
      const state = await runtime.pairBrowserStatus();
      if (state.state === "paired") {
        stopPolling();
        await signedIn();
      } else if (state.state === "failed") {
        stopPolling();
        setMode("signin");
        showError(state.message ?? "Sign-in with Microsoft didn't finish. Try again.");
      } else if (state.state === "idle" && mode === "browser") {
        stopPolling();
        setMode("signin");
      }
    } catch {
      // The runtime is briefly busy (it is pairing): ask again on the next tick.
    } finally {
      checking = false;
    }
  }

  async function cancelBrowser() {
    stopPolling();
    setMode("signin");
    await runtime.pairBrowserCancel().catch(() => undefined);
  }

  function setMode(next: Mode) {
    mode = next;
    error.hidden = true;
    clear(fields);
    microsoft.hidden = mode === "browser";
    cancel.hidden = mode !== "browser";
    if (mode === "browser") {
      title.textContent = "Continue in your browser";
      lead.textContent = "Sign in with your Microsoft work account in the browser window that just opened. This window continues by itself when you're done.";
      fields.append(reopen);
    } else {
      title.textContent = "Sign in to Chief of Staff";
      lead.textContent = "Use your Microsoft work account. Signing in also connects this computer to your account.";
      fields.append(
        h("label", { for: "server" }, "Server address"),
        server,
        h("label", { for: "name" }, "Name for this computer"),
        name,
      );
    }
  }
  setMode("signin");

  const form = h("form", { class: "card form", novalidate: true, onsubmit: (e: Event) => void startMicrosoft(e) }, fields, error, microsoft, cancel);

  return {
    el: h(
      "section",
      { class: "view", "aria-labelledby": "pair-title" },
      h("div", { class: "hero" }, orb(96), title),
      lead,
      form,
    ),
    dispose: () => {
      stopPolling();
      if (mode === "browser" && !finished) void runtime.pairBrowserCancel().catch(() => undefined);
    },
  };
}

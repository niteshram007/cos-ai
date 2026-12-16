import { listen } from "@tauri-apps/api/event";
import { openUrl } from "@tauri-apps/plugin-opener";

import { RuntimeError, runtime, shell, type PairLink } from "../api";
import { clear, h, orb } from "../dom";
import { defaultDeviceName, type Ctx, type View } from "../shared";

const CODE = /^[A-Z0-9]{4}-?[A-Z0-9]{4}$/;
const EMAIL = /^[^\s@]+@[^\s@]+$/;

/**
 * "mfa": the password was right and two-step verification is on, so ask for a code.
 * "browser": "Sign in with Microsoft" is waiting for the system browser to come back.
 */
type Mode = "password" | "code" | "mfa" | "browser";

/** 6 digits, or a recovery code grouped as XXXX-XXXX-XXXX-XXXX. */
function normaliseCode(raw: string, recovery: boolean): string {
  if (!recovery) return raw.replace(/\D/g, "").slice(0, 6);
  const chars = raw.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 16);
  return (chars.match(/.{1,4}/g) ?? []).join("-");
}

/** Messages for the runtime's /pair-password error reasons. */
const SIGNIN_ERRORS: Record<string, string> = {
  wrong_password: "Wrong email or password.",
  suspended: "This account is suspended. Contact your administrator.",
  rate_limited: "Too many sign-in attempts. Try again in 15 minutes.",
  password_disabled: "Password sign-in is turned off on this server. Use a pairing code from your administrator instead.",
};

export function pairView(ctx: Ctx): View {
  const status = ctx.status();
  let mode: Mode = "password";

  // Shared between both forms.
  const server = h("input", {
    id: "server",
    type: "url",
    required: true,
    placeholder: "https://cos.yourcompany.com",
    value: status?.server_url ?? "",
    autocomplete: "url",
  });
  const name = h("input", {
    id: "name",
    required: true,
    maxlength: 128,
    value: status?.device_name ?? defaultDeviceName(ctx.platform),
  });
  const error = h("p", { class: "error", role: "alert", hidden: true });

  // Sign in (email + password).
  const email = h("input", {
    id: "email",
    type: "email",
    required: true,
    placeholder: "you@yourcompany.com",
    autocomplete: "username",
    spellcheck: false,
    maxlength: 320,
  });
  const password = h("input", {
    id: "password",
    type: "password",
    required: true,
    autocomplete: "current-password",
    maxlength: 1024,
  });

  // Pairing code.
  const code = h("input", {
    id: "code",
    required: true,
    placeholder: "XXXX-XXXX",
    maxlength: 9,
    autocomplete: "one-time-code",
    autocapitalize: "characters",
    spellcheck: false,
    class: "code-input",
  });

  // Two-step verification code (after a correct password).
  const mfaLabel = h("label", { for: "mfa-code" });
  const mfaCode = h("input", {
    id: "mfa-code",
    required: true,
    spellcheck: false,
    autocorrect: "off",
    class: "code-input",
    "aria-describedby": "mfa-hint",
  });
  const mfaHint = h("p", { class: "hint", id: "mfa-hint" });
  let recovery = false;
  const recoveryToggle = h("button", { class: "btn-link form-switch", type: "button", onclick: () => setRecovery(!recovery) });
  // While the code step is showing, the email and password are kept here to send again with the
  // code; dropped as soon as the step ends (success, "Back", or leaving the screen).
  let pending: { serverUrl: string; email: string; password: string; deviceName: string } | null = null;

  function setRecovery(on: boolean) {
    recovery = on;
    mfaCode.value = "";
    mfaCode.setAttribute("inputmode", on ? "text" : "numeric");
    mfaCode.setAttribute("autocomplete", on ? "off" : "one-time-code");
    mfaCode.setAttribute("autocapitalize", on ? "characters" : "off");
    mfaCode.setAttribute("maxlength", on ? "19" : "6");
    mfaCode.setAttribute("placeholder", on ? "XXXX-XXXX-XXXX-XXXX" : "123456");
    mfaCode.classList.toggle("is-recovery", on);
    mfaLabel.textContent = on ? "Recovery code" : "6-digit code";
    mfaHint.textContent = on
      ? "One of the codes you saved when you turned on two-step verification. Each works once."
      : "Open your authenticator app and enter the code it shows for COS AI.";
    recoveryToggle.textContent = on ? "Use a code from the app instead" : "Use a recovery code";
    lead.textContent = on
      ? "Enter one of your recovery codes."
      : "Enter the 6-digit code from the authenticator app on your phone.";
    error.hidden = true;
    mfaCode.focus();
  }

  mfaCode.addEventListener("input", () => {
    const value = normaliseCode(mfaCode.value, recovery);
    if (value !== mfaCode.value) mfaCode.value = value;
    // A full 6-digit code signs in straight away.
    if (!recovery && /^\d{6}$/.test(value) && !submit.disabled) form.requestSubmit();
  });

  const submit = h("button", { class: "btn btn-primary", type: "submit" }, "Sign in");
  const switcher = h("button", {
    class: "btn-link form-switch",
    type: "button",
    onclick: () => (mode === "browser" ? void cancelBrowser() : setMode(mode === "password" ? "code" : "password")),
  });
  const title = h("h1", { id: "pair-title" });
  const lead = h("p", { class: "lead" });
  const fields = h("div", { class: "form" });

  // "Sign in with Microsoft": the server's sign-in opens in the system browser, which hands a
  // one-time pairing code back to this computer (see cos_runtime/browser_signin.py).
  const msLogo = h("span", { class: "ms-logo", "aria-hidden": "true" }, h("span"), h("span"), h("span"), h("span"));
  const microsoft = h(
    "button",
    { class: "btn btn-microsoft", type: "button", onclick: () => void startMicrosoft() },
    msLogo,
    "Sign in with Microsoft",
  );
  const alternatives = h("div", { class: "signin-alt" }, h("p", { class: "signin-or" }, h("span", {}, "or")), microsoft);
  let browserUrl = "";
  let poll: number | undefined;
  let checking = false;
  let finished = false;
  const reopen = h("button", { class: "btn-link", type: "button", onclick: () => void openBrowser() }, "Open the browser again");

  const showError = (message: string, offerCode = false) => {
    clear(error);
    error.append(message);
    if (offerCode) {
      error.append(
        " ",
        h("button", { class: "btn-link", type: "button", onclick: () => setMode("code") }, "Use a pairing code"),
      );
    }
    error.hidden = false;
  };

  const submitLabel = () => (mode === "password" ? "Sign in" : mode === "code" ? "Pair this computer" : "Verify");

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

  async function startMicrosoft() {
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
        setMode("password");
        showError(state.message ?? "Sign-in with Microsoft didn't finish. Try again.");
      } else if (state.state === "idle" && mode === "browser") {
        stopPolling();
        setMode("password");
      }
    } catch {
      // The runtime is briefly busy (it is pairing): ask again on the next tick.
    } finally {
      checking = false;
    }
  }

  async function cancelBrowser() {
    stopPolling();
    setMode("password");
    await runtime.pairBrowserCancel().catch(() => undefined);
  }

  function setMode(next: Mode) {
    mode = next;
    error.hidden = true;
    clear(fields);
    if (mode !== "mfa") pending = null;
    submit.hidden = mode === "browser";
    alternatives.hidden = mode !== "password";
    if (mode === "browser") {
      title.textContent = "Continue in your browser";
      lead.textContent = "Sign in with your Microsoft work account in the browser window that just opened. This window carries on by itself when you're done.";
      fields.append(
        h("p", { class: "hint" }, "Signing in connects this computer to your account, the same as signing in here with a password."),
        reopen,
      );
      switcher.textContent = "Cancel";
    } else if (mode === "mfa") {
      title.textContent = "Two-step verification";
      fields.append(mfaLabel, mfaCode, mfaHint, recoveryToggle);
      setRecovery(false);
      switcher.textContent = "Back to sign in";
    } else if (mode === "password") {
      title.textContent = "Sign in to COS AI";
      lead.textContent = "Sign in with your work account. This also connects this computer, so COS AI can run tasks here within the permissions you set.";
      fields.append(
        h("label", { for: "server" }, "COS AI server"),
        server,
        h("label", { for: "email" }, "Work email"),
        email,
        h("label", { for: "password" }, "Password"),
        password,
        h("label", { for: "name" }, "Name for this computer"),
        name,
      );
      switcher.textContent = "Use a pairing code instead";
    } else {
      title.textContent = "Pair with a code";
      lead.textContent = "Pairing lets COS AI run tasks on this computer, within the permissions you set here.";
      fields.append(
        h("label", { for: "server" }, "COS AI server"),
        server,
        h("label", { for: "code" }, "Pairing code"),
        code,
        h("p", { class: "hint" }, "Ask your administrator for a pairing code. A code works once and expires in 10 minutes."),
        h("label", { for: "name" }, "Name for this computer"),
        name,
      );
      switcher.textContent = "Sign in with email and password instead";
    }
    submit.textContent = submitLabel();
  }

  const prefill = (link: PairLink | null) => {
    if (!link) return;
    setMode("code");
    code.value = link.code;
    if (link.server) server.value = link.server;
  };
  setMode("password");
  void shell.pendingPair().then(prefill).catch(() => undefined);
  let unlisten: (() => void) | undefined;
  void listen<PairLink>("pair-link", (e) => prefill(e.payload)).then((fn) => (unlisten = fn));

  const onSubmit = async (e: Event) => {
    e.preventDefault();
    if (mode === "browser") return;
    error.hidden = true;
    if (submit.disabled) return;
    const serverUrl = server.value.trim().replace(/\/+$/, "");
    const local = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(serverUrl);
    const deviceName = name.value.trim() || defaultDeviceName(ctx.platform);
    if (mode !== "mfa" && !serverUrl.startsWith("https://") && !local) {
      showError("The server address must start with https://");
      return;
    }
    const busyLabel = mode === "code" ? "Pairing…" : mode === "mfa" ? "Checking…" : "Signing in…";
    const tried = mode;
    let attempt: () => Promise<unknown>;
    if (mode === "mfa") {
      const sent = pending;
      if (!sent) {
        setMode("password");
        return;
      }
      const value = mfaCode.value.trim();
      if (recovery ? value.replace(/-/g, "").length !== 16 : !/^\d{6}$/.test(value)) {
        showError(recovery ? "Enter your 16-character recovery code." : "Enter the 6-digit code from your authenticator app.");
        mfaCode.focus();
        return;
      }
      attempt = () => runtime.pairPassword(sent.serverUrl, sent.email, sent.password, sent.deviceName, value);
    } else if (mode === "password") {
      const address = email.value.trim();
      const secret = password.value;
      if (!EMAIL.test(address)) {
        showError("Enter your work email address.");
        return;
      }
      if (!secret) {
        showError("Enter your password.");
        return;
      }
      attempt = () => runtime.pairPassword(serverUrl, address, secret, deviceName);
      pending = { serverUrl, email: address, password: secret, deviceName };
    } else {
      const pairCode = code.value.trim().toUpperCase();
      if (!CODE.test(pairCode)) {
        showError("Enter the 8-character pairing code.");
        return;
      }
      attempt = () => runtime.pair(serverUrl, pairCode, deviceName);
    }
    submit.disabled = true;
    submit.textContent = busyLabel;
    try {
      await attempt();
      pending = null;
      await signedIn();
    } catch (err) {
      const reason = err instanceof RuntimeError ? err.reason : null;
      const message = err instanceof Error ? err.message : String(err);
      if (reason === "mfa_required" && tried === "password" && pending) {
        // Password accepted; two-step verification is on for this account.
        setMode("mfa");
      } else if (reason === "wrong_code" || (tried === "mfa" && reason === "mfa_required")) {
        showError(
          recovery
            ? "That recovery code didn't work. Check it and try again."
            : "That code didn't work. Check the time on this computer and try again.",
        );
        mfaCode.value = "";
        mfaCode.focus();
      } else if (tried === "mfa" && reason === "wrong_password") {
        // The password stopped working meanwhile (changed or reset): start again.
        setMode("password");
        showError(SIGNIN_ERRORS.wrong_password);
      } else if (reason && SIGNIN_ERRORS[reason]) showError(SIGNIN_ERRORS[reason], reason === "password_disabled");
      else if (reason === "unreachable") showError(`Couldn't reach the server. Check the address and your connection. (${message})`);
      else showError(message);
    } finally {
      // Never keep the password around after an attempt (only `pending`, during the code step).
      password.value = "";
      if (mode !== "mfa") pending = null;
      submit.disabled = false;
      submit.textContent = submitLabel();
    }
  };

  const form = h("form", { class: "card form", novalidate: true, onsubmit: onSubmit }, fields, error, submit, alternatives, switcher);

  return {
    el: h(
      "section",
      { class: "view", "aria-labelledby": "pair-title" },
      h("div", { class: "hero" }, orb(96), title),
      lead,
      form,
    ),
    dispose: () => {
      password.value = "";
      pending = null;
      unlisten?.();
      stopPolling();
      if (mode === "browser" && !finished) void runtime.pairBrowserCancel().catch(() => undefined);
    },
  };
}

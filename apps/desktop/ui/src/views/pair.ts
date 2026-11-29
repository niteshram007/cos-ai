import { listen } from "@tauri-apps/api/event";

import { RuntimeError, runtime, shell, type PairLink } from "../api";
import { clear, h, orb } from "../dom";
import { defaultDeviceName, type Ctx, type View } from "../shared";

const CODE = /^[A-Z0-9]{4}-?[A-Z0-9]{4}$/;
const EMAIL = /^[^\s@]+@[^\s@]+$/;

type Mode = "password" | "code";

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

  const submit = h("button", { class: "btn btn-primary", type: "submit" }, "Sign in");
  const switcher = h("button", { class: "btn-link form-switch", type: "button", onclick: () => setMode(mode === "password" ? "code" : "password") });
  const title = h("h1", { id: "pair-title" });
  const lead = h("p", { class: "lead" });
  const fields = h("div", { class: "form" });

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

  function setMode(next: Mode) {
    mode = next;
    error.hidden = true;
    clear(fields);
    if (mode === "password") {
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
      submit.textContent = "Sign in";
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
      submit.textContent = "Pair this computer";
      switcher.textContent = "Sign in with email and password instead";
    }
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
    error.hidden = true;
    const serverUrl = server.value.trim().replace(/\/+$/, "");
    const local = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(serverUrl);
    const deviceName = name.value.trim() || defaultDeviceName(ctx.platform);
    if (!serverUrl.startsWith("https://") && !local) {
      showError("The server address must start with https://");
      return;
    }
    const busyLabel = mode === "password" ? "Signing in…" : "Pairing…";
    const idleLabel = submit.textContent ?? "";
    let attempt: () => Promise<unknown>;
    if (mode === "password") {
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
      await ctx.refresh();
      ctx.navigate("home");
      // Signed in: show the workspace (Home has "Open workspace" if this fails).
      void shell.openWorkspace().catch(() => undefined);
    } catch (err) {
      const reason = err instanceof RuntimeError ? err.reason : null;
      const message = err instanceof Error ? err.message : String(err);
      if (reason && SIGNIN_ERRORS[reason]) showError(SIGNIN_ERRORS[reason], reason === "password_disabled");
      else if (reason === "unreachable") showError(`Couldn't reach the server. Check the address and your connection. (${message})`);
      else showError(message);
    } finally {
      // Never keep the password around after an attempt.
      password.value = "";
      submit.disabled = false;
      submit.textContent = idleLabel;
    }
  };

  const form = h("form", { class: "card form", novalidate: true, onsubmit: onSubmit }, fields, error, submit, switcher);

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
      unlisten?.();
    },
  };
}

"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api, ApiError, desktopAction, inDesktopApp, loginUrl } from "@cos/api-client";
import { CodeField, codeComplete } from "@/components/mfa";
import { Orb } from "@/components/Orb";

const ERRORS: Record<string, string> = {
  expired_or_invalid_state: "Your sign-in session expired. Please try again.",
  signin_failed: "Microsoft sign-in failed. Please try again.",
  wrong_tenant: "That account is not in your organisation's tenant.",
  not_allowed: "This account is not authorised to use Chief of Staff.",
  microsoft_not_configured: "Microsoft sign-in isn't set up on this server yet. Sign in with your email and password.",
  link_invalid: "This sign-in link has expired or was already used. Ask for a new one.",
  desktop_link_invalid: "The desktop app's sign-in link expired. Close this window and open the workspace again.",
};

/** Not failures: shown as a neutral note above the form. */
const NOTICES: Record<string, string> = {
  idle: "You were signed out after a period of inactivity.",
  link_needs_mfa: "This account uses two-step verification; sign in with your password and code.",
};

const field =
  "mt-1 w-full rounded-md border border-line-strong bg-white px-3 py-2.5 text-sm text-slate-900 transition focus:border-brand-400 focus:outline-none focus:ring-3 focus:ring-brand-500/15";

/** "too many failed attempts; try again in 15 minutes" -> "Too many failed attempts. Try again in 15 minutes." */
function sentence(detail: unknown, fallback: string): string {
  if (typeof detail !== "string" || !detail) return fallback;
  const parts = detail.split(/;\s*/).map((p) => p.charAt(0).toUpperCase() + p.slice(1));
  return `${parts.join(". ")}.`;
}

function ErrorNote({ children }: { children: React.ReactNode }) {
  return (
    <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
      {children}
    </div>
  );
}

function PasswordForm() {
  const router = useRouter();
  const [step, setStep] = useState<"password" | "code">("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [challenge, setChallenge] = useState("");
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const codeRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api.passwordLogin(email, password);
      setPassword("");
      if (r.status === "mfa_required") {
        setChallenge(r.challenge);
        setCode("");
        setRecovery(false);
        setStep("code");
        setBusy(false);
        return;
      }
      router.replace("/app");
    } catch (err) {
      setPassword("");
      if (err instanceof ApiError && err.status === 429) setError(sentence(err.detail, "Too many failed attempts. Try again in 15 minutes."));
      else if (err instanceof ApiError && err.status === 403) setError(refusal(err.detail));
      else if (err instanceof ApiError && err.status === 401) setError("Wrong email or password.");
      else setError("Sign-in failed. Please try again.");
      setBusy(false);
    }
  };

  const startOver = (message: string | null) => {
    setStep("password");
    setChallenge("");
    setCode("");
    setError(message);
    requestAnimationFrame(() => passwordRef.current?.focus());
  };

  const verify = async (value: string) => {
    if (busy || !codeComplete(value, recovery)) return;
    setBusy(true);
    setError(null);
    try {
      await api.passwordVerify(challenge, value);
      router.replace("/app");
    } catch (err) {
      setCode("");
      setBusy(false);
      const detail = err instanceof ApiError ? err.detail : null;
      if (err instanceof ApiError && err.status === 401 && typeof detail === "string" && detail.startsWith("sign-in expired")) {
        startOver("That took too long. Enter your password again.");
        return;
      }
      if (err instanceof ApiError && err.status === 401)
        setError(
          recovery
            ? "That recovery code didn't work. Check it and try again. Each code works only once."
            : "That code didn't work. Check your authenticator app and try again.",
        );
      else if (err instanceof ApiError && err.status === 429) setError(sentence(detail, "Too many failed attempts. Try again in 15 minutes."));
      else if (err instanceof ApiError && err.status === 403) setError(refusal(err.detail));
      else setError("Sign-in failed. Please try again.");
      requestAnimationFrame(() => codeRef.current?.focus());
    }
  };

  if (step === "code")
    return (
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void verify(code);
        }}
        className="mt-6 space-y-4"
        aria-labelledby="code-step-title"
      >
        <div>
          <h2 id="code-step-title" className="text-[15px] font-semibold text-slate-900">
            Two-step verification
          </h2>
          <p className="mt-1 text-sm text-slate-500">
            {recovery ? "Enter one of your recovery codes." : "Enter the 6-digit code from the authenticator app on your phone."}
          </p>
        </div>
        <CodeField
          id="signin-code"
          value={code}
          onChange={(v) => {
            setCode(v);
            // A full 6-digit code signs in straight away.
            if (!recovery && codeComplete(v, false)) void verify(v);
          }}
          recovery={recovery}
          onRecoveryChange={(on) => {
            setRecovery(on);
            setError(null);
          }}
          inputRef={codeRef}
          autoFocus
          disabled={busy}
          label="Code"
          className={field}
          labelClassName="block text-sm text-slate-700"
          hint={false}
        />
        {error && <ErrorNote>{error}</ErrorNote>}
        <button
          type="submit"
          disabled={busy || !codeComplete(code, recovery)}
          className="w-full rounded-md bg-slate-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-slate-700 disabled:opacity-50"
        >
          {busy ? "Checking…" : "Verify"}
        </button>
        <button type="button" onClick={() => startOver(null)} className="text-[13px] text-slate-500 hover:text-slate-800">
          Back to sign in
        </button>
      </form>
    );

  return (
    <form onSubmit={submit} className="mt-6 space-y-4">
      <label className="block text-sm">
        <span className="text-slate-700">Work email</span>
        <input type="email" required autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} className={field} />
      </label>
      <label className="block text-sm">
        <span className="text-slate-700">Password</span>
        <input ref={passwordRef} type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className={field} />
      </label>
      {error && <ErrorNote>{error}</ErrorNote>}
      <button
        type="submit"
        disabled={busy}
        className="w-full rounded-md bg-slate-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-slate-700 disabled:opacity-50"
      >
        {busy ? "Signing in…" : "Sign in"}
      </button>
      <p className="text-xs text-slate-500">Your administrator gives you your password. Forgot it? Ask them to reset it.</p>
    </form>
  );
}

function MicrosoftButton({ secondary }: { secondary: boolean }) {
  return (
    /* Full-page navigation: the OAuth flow is a server redirect, not a fetch. */
    <a
      href={loginUrl("/app")}
      className={`mt-4 flex w-full items-center justify-center gap-2 rounded-md px-4 py-2.5 text-sm font-medium transition ${secondary ? "border border-line-strong bg-white text-slate-800 hover:bg-slate-50" : "mt-6 bg-slate-900 text-white hover:bg-slate-700"}`}
    >
      <svg width="16" height="16" viewBox="0 0 21 21" aria-hidden="true">
        <rect x="1" y="1" width="9" height="9" fill="#f25022" />
        <rect x="11" y="1" width="9" height="9" fill="#7fba00" />
        <rect x="1" y="11" width="9" height="9" fill="#00a4ef" />
        <rect x="11" y="11" width="9" height="9" fill="#ffb900" />
      </svg>
      Sign in with Microsoft
    </a>
  );
}

function LoginCard() {
  const params = useSearchParams();
  const error = params.get("error");
  // Until /methods answers, assume Microsoft (the original behaviour) so the page is never empty.
  const [methods, setMethods] = useState<{ microsoft: boolean; password: boolean } | null>(null);
  const [moving, setMoving] = useState<string | null>(null);

  useEffect(() => {
    // Inside the desktop app, sign-in happens in the app itself: ask the shell to reconnect.
    if (inDesktopApp() && !error) {
      desktopAction("reauth");
      return;
    }
    api
      .signInMethods(window.location.origin)
      .then((m) => {
        // Opened from an address sign-in refuses (e.g. the server's IP): go to the app's own.
        if (m.origin_ok === false && m.public_url && /^https?:\/\//.test(m.public_url)) {
          setMoving(m.public_url);
          window.location.replace(`${m.public_url}/login${window.location.search}`);
          return;
        }
        setMethods(m);
      })
      .catch(() => setMethods({ microsoft: true, password: false }));
  }, [error]);

  return (
    <div className="w-full max-w-sm rounded-lg border border-line bg-white p-8 shadow-sm">
      <div className="mb-5 flex justify-center">
        <Orb size={44} />
      </div>
      <h1 className="text-center text-2xl font-semibold tracking-tight text-slate-900">Chief of Staff</h1>
      <p className="mt-1 text-center text-sm text-slate-500">Sign in with your work account to continue.</p>
      {error && NOTICES[error] ? (
        <div role="status" className="mt-4 rounded-lg border border-brand-200 bg-brand-50 p-3 text-sm text-brand-800">
          {NOTICES[error]}
        </div>
      ) : error ? (
        <div role="alert" className="mt-4 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
          {ERRORS[error] ?? "Sign-in failed."}
        </div>
      ) : null}
      {!methods && <p className="mt-6 text-sm text-slate-500">{moving ? `Taking you to ${moving}…` : "Loading…"}</p>}
      {/* Two ways in: Microsoft opens the workspace (everyone, admins too); the password +
          authenticator code is the admin sign-in and opens the admin console. */}
      {methods?.microsoft && (
        <>
          <MicrosoftButton secondary={false} />
          <p className="mt-2 text-center text-xs text-slate-500">Opens your workspace: chat, meetings and commitments.</p>
        </>
      )}
      {methods?.password &&
        (methods.microsoft ? (
          <details className="mt-5 text-sm">
            <summary className="cursor-pointer text-center text-slate-500 hover:text-slate-800">Administrator sign-in</summary>
            <p className="mt-3 text-xs text-slate-500">
              Your password, then the code from your authenticator app. It opens the admin console (people, AI
              models, usage). For your own workspace, sign in with Microsoft.
            </p>
            <PasswordForm />
          </details>
        ) : (
          <PasswordForm />
        ))}
      {methods && !methods.password && !methods.microsoft && (
        <p className="mt-6 text-sm text-slate-500">No sign-in method is enabled on this server. Contact your administrator.</p>
      )}
    </div>
  );
}

/** A 403 from sign-in: say which check refused it (2026-12-21: every 403 used to read as
 *  "suspended", including a sign-in opened from an address other than the app's own). */
function refusal(detail: unknown): string {
  const d = typeof detail === "string" ? detail : "";
  if (d.startsWith("cross-site")) {
    const at = d.match(/sign in at (https?:\/\/\S+)/)?.[1];
    return `This page was opened from a different address than the app's, so sign-in was refused. ${at ? `Open ${at} and sign in there.` : "Open the app's usual address and sign in there."}`;
  }
  if (d.includes("suspended")) return "This account is suspended. Contact your administrator.";
  return "Sign-in was refused. Contact your administrator.";
}

export default function LoginPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <Suspense>
        <LoginCard />
      </Suspense>
    </main>
  );
}

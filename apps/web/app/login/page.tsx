"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api, ApiError, desktopAction, inDesktopApp, loginUrl } from "@cos/api-client";
import { Orb } from "@/components/Orb";

const ERRORS: Record<string, string> = {
  expired_or_invalid_state: "Your sign-in session expired. Please try again.",
  signin_failed: "Microsoft sign-in failed. Please try again.",
  wrong_tenant: "That account is not in your organisation's tenant.",
  not_allowed: "This account is not authorised to use COS AI.",
  microsoft_not_configured: "Microsoft sign-in isn't set up on this server yet. Sign in with your email and password.",
  link_invalid: "This sign-in link has expired or was already used. Ask for a new one.",
  desktop_link_invalid: "The desktop app's sign-in link expired. Close this window and open the workspace again.",
};

const field =
  "mt-1 w-full rounded-xl border border-line-strong bg-white px-3 py-2.5 text-sm text-slate-900 transition focus:border-brand-400 focus:outline-none focus:ring-3 focus:ring-brand-500/15";

function PasswordForm() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.passwordLogin(email, password);
      router.replace("/app");
    } catch (err) {
      setPassword("");
      if (err instanceof ApiError && err.status === 429) setError("Too many failed attempts. Try again in 15 minutes.");
      else if (err instanceof ApiError && err.status === 403) setError("This account is suspended. Contact your administrator.");
      else if (err instanceof ApiError && err.status === 401) setError("Wrong email or password.");
      else setError("Sign-in failed. Please try again.");
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="mt-6 space-y-4">
      <label className="block text-sm">
        <span className="text-slate-700">Work email</span>
        <input type="email" required autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} className={field} />
      </label>
      <label className="block text-sm">
        <span className="text-slate-700">Password</span>
        <input type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className={field} />
      </label>
      {error && (
        <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
          {error}
        </div>
      )}
      <button
        type="submit"
        disabled={busy}
        className="w-full rounded-xl bg-slate-900 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-slate-700 disabled:opacity-50"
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
      className={`mt-4 flex w-full items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-medium transition ${secondary ? "border border-line-strong bg-white text-slate-800 hover:bg-slate-50" : "mt-6 bg-slate-900 text-white hover:bg-slate-700"}`}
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

  useEffect(() => {
    // Inside the desktop app, sign-in happens in the app itself: ask the shell to reconnect.
    if (inDesktopApp() && !error) {
      desktopAction("reauth");
      return;
    }
    api.signInMethods().then(setMethods).catch(() => setMethods({ microsoft: true, password: false }));
  }, [error]);

  return (
    <div className="w-full max-w-sm animate-fade-up rounded-2xl border border-line bg-white p-8 shadow-[0_1px_2px_rgb(0_0_0/0.04),0_16px_40px_-20px_rgb(0_0_0/0.15)]">
      <div className="mb-5 flex justify-center">
        <Orb size={44} />
      </div>
      <h1 className="text-center text-2xl font-semibold tracking-tight text-slate-900">COS AI</h1>
      <p className="mt-1 text-center text-sm text-slate-500">Your autonomous chief of staff. Sign in to continue.</p>
      {error && (
        <div role="alert" className="mt-4 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
          {ERRORS[error] ?? "Sign-in failed."}
        </div>
      )}
      {!methods && <p className="mt-6 text-sm text-slate-500">Loading…</p>}
      {methods?.password && <PasswordForm />}
      {methods?.microsoft && <MicrosoftButton secondary={methods.password} />}
      {methods && !methods.password && !methods.microsoft && (
        <p className="mt-6 text-sm text-slate-500">No sign-in method is enabled on this server. Contact your administrator.</p>
      )}
    </div>
  );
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

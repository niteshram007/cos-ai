"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { loginUrl } from "@cos/api-client";

const ERRORS: Record<string, string> = {
  expired_or_invalid_state: "Your sign-in session expired. Please try again.",
  signin_failed: "Microsoft sign-in failed. Please try again.",
  wrong_tenant: "That account is not in your organisation's tenant.",
  not_allowed: "This account is not authorised to use Chief of Staff.",
};

function LoginCard() {
  const params = useSearchParams();
  const error = params.get("error");
  return (
    <div className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
      <h1 className="text-xl font-semibold">Chief of Staff</h1>
      <p className="mt-1 text-sm text-slate-500">Sign in with your work account to continue.</p>
      {error && (
        <div role="alert" className="mt-4 rounded-md bg-rose-50 p-3 text-sm text-rose-800">
          {ERRORS[error] ?? "Sign-in failed."}
        </div>
      )}
      {/* Full-page navigation: the OAuth flow is a server redirect, not a fetch. */}
      <a
        href={loginUrl("/app")}
        className="mt-6 flex w-full items-center justify-center gap-2 rounded-md bg-brand-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-brand-700"
      >
        <svg width="16" height="16" viewBox="0 0 21 21" aria-hidden="true">
          <rect x="1" y="1" width="9" height="9" fill="#f25022" />
          <rect x="11" y="1" width="9" height="9" fill="#7fba00" />
          <rect x="1" y="11" width="9" height="9" fill="#00a4ef" />
          <rect x="11" y="11" width="9" height="9" fill="#ffb900" />
        </svg>
        Sign in with Microsoft
      </a>
    </div>
  );
}

export default function LoginPage() {
  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <Suspense>
        <LoginCard />
      </Suspense>
    </main>
  );
}

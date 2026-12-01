"use client";

import type { Me } from "@cos/api-client";
import { MfaSetupFlow } from "@/components/mfa";
import { Orb } from "@/components/Orb";

/** Two-step verification is mandatory for this account and not set up yet: nothing else until it is. */
export function MfaSetupGate({ me, onDone, onLogout }: { me: Me; onDone: () => void; onLogout: () => void }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-lg animate-fade-up rounded-2xl border border-line bg-white p-6 shadow-[0_1px_2px_rgb(0_0_0/0.04),0_16px_40px_-20px_rgb(0_0_0/0.15)] sm:p-8">
        <div className="mb-4 flex justify-center">
          <Orb size={44} />
        </div>
        <h1 className="text-center text-xl font-semibold tracking-tight text-slate-900">Set up two-step verification</h1>
        <p className="mt-2 mb-6 text-center text-sm text-slate-500">
          Your organisation asks everyone using COS AI to sign in with a password and a code from an authenticator app.
          It takes about a minute.
        </p>
        <MfaSetupFlow email={me.email} onDone={onDone} />
        <div className="mt-6 border-t border-line pt-4 text-center text-[13px] text-slate-500">
          Signed in as <span className="font-medium text-slate-700">{me.email}</span> ·{" "}
          <button type="button" onClick={onLogout} className="font-medium text-slate-600 underline-offset-2 hover:text-slate-900 hover:underline">
            Sign out
          </button>
        </div>
      </div>
    </main>
  );
}

"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { Orb } from "@/components/Orb";

const ERRORS: Record<string, string> = {
  account_mismatch:
    "You signed in to Microsoft with a different account than your COS AI account. Try again and pick the account with the same email address.",
  already_linked: "That Microsoft account is already connected to another COS AI account. Ask your administrator.",
  not_configured: "Microsoft 365 isn't set up on this server yet. Ask your administrator.",
  expired: "The connection request expired. Start again from Settings.",
  signin_failed: "Microsoft sign-in didn't complete. Start again from Settings.",
};

function Result() {
  const error = useSearchParams().get("error");
  return (
    <div className="w-full max-w-md animate-fade-up rounded-2xl border border-line bg-white p-8 text-center shadow-[0_1px_2px_rgb(0_0_0/0.04),0_16px_40px_-20px_rgb(0_0_0/0.15)]">
      <div className="mb-6 flex justify-center">
        <Orb size={44} state={error ? "idle" : "speaking"} />
      </div>
      <h1 className="text-xl font-semibold tracking-tight text-slate-900">
        {error ? "Microsoft 365 wasn't connected" : "Microsoft 365 is connected"}
      </h1>
      <p className="mt-3 text-sm text-slate-500">
        {error
          ? (ERRORS[error] ?? "Something went wrong. Start again from Settings.")
          : "COS AI is syncing your mail, calendar and Teams chats now. You can close this tab and go back to the app."}
      </p>
    </div>
  );
}

export default function MicrosoftConnectedPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <Suspense>
        <Result />
      </Suspense>
    </main>
  );
}

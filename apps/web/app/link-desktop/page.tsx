"use client";

/*
 * "Sign in with Microsoft" from the desktop app. The app opens /api/v1/auth/login with
 * next=/link-desktop?port=…&state=…; after Microsoft sign-in this page makes a one-time pairing
 * code for the signed-in account and hands it to the app on this computer, at its one-shot
 * loopback listener (http://127.0.0.1:<port>/callback). The app accepts it only with the random
 * `state` it made for that attempt.
 */

import { Suspense, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ApiError, api, errorText, loginUrl } from "@cos/api-client";
import { Orb } from "@/components/Orb";

const PORT = /^\d{4,5}$/;
const STATE = /^[A-Za-z0-9_-]{32,128}$/;

type Phase = { kind: "working" } | { kind: "returning"; email: string } | { kind: "error"; message: string };

function LinkDesktop() {
  const params = useSearchParams();
  const port = params.get("port") ?? "";
  const state = params.get("state") ?? "";
  const portNumber = Number(port);
  const valid = PORT.test(port) && portNumber >= 1024 && portNumber <= 65535 && STATE.test(state);
  const [phase, setPhase] = useState<Phase>(() =>
    valid
      ? { kind: "working" }
      : { kind: "error", message: "This link is incomplete. Start again from the COS AI desktop app." },
  );
  const started = useRef(false);

  useEffect(() => {
    if (started.current || !valid) return;
    started.current = true;
    // Only ever this computer's loopback address, on the port the app chose.
    const backToApp = (query: string) =>
      window.location.replace(`http://127.0.0.1:${portNumber}/callback?state=${encodeURIComponent(state)}&${query}`);

    (async () => {
      let email: string;
      try {
        email = (await api.me()).email;
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          window.location.replace(loginUrl(`/link-desktop?port=${portNumber}&state=${encodeURIComponent(state)}`));
          return;
        }
        setPhase({ kind: "error", message: errorText(err, "Couldn't check your sign-in.") });
        return;
      }
      try {
        const { code } = await api.pairingCode();
        setPhase({ kind: "returning", email });
        backToApp(`code=${encodeURIComponent(code)}`);
      } catch (err) {
        const message = errorText(err, "Couldn't connect this computer.");
        setPhase({ kind: "error", message });
        backToApp(`error=${encodeURIComponent(message)}`); // so the app stops waiting
      }
    })();
  }, [valid, portNumber, state]);

  const error = phase.kind === "error";
  return (
    <div className="w-full max-w-md animate-fade-up rounded-2xl border border-line bg-white p-8 text-center shadow-[0_1px_2px_rgb(0_0_0/0.04),0_16px_40px_-20px_rgb(0_0_0/0.15)]">
      <div className="mb-6 flex justify-center">
        <Orb size={44} state={error ? "idle" : "speaking"} />
      </div>
      <h1 className="text-xl font-semibold tracking-tight text-slate-900">
        {error ? "This computer wasn't connected" : "Connecting the COS AI app"}
      </h1>
      <p className="mt-3 text-sm text-slate-500">
        {phase.kind === "error"
          ? phase.message
          : phase.kind === "returning"
            ? `Signed in as ${phase.email}. Returning to the desktop app… If nothing happens, check that COS AI is still open on this computer and start again there.`
            : "Checking your sign-in…"}
      </p>
    </div>
  );
}

export default function LinkDesktopPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10">
      <Suspense>
        <LinkDesktop />
      </Suspense>
    </main>
  );
}

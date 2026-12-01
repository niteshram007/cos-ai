"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError, errorText, onReauthRequired, type ReauthNeeds } from "@cos/api-client";
import { ErrorBox, btn, btnPrimary, input } from "@cos/ui";
import { Dialog } from "@/components/Dialog";
import { CodeField, codeComplete } from "@/components/mfa";

/**
 * Answers the API client's "reauth_required" (a sensitive action needs a fresh check): opens
 * "Confirm it's you", and the client retries the original request once it succeeds. Cancelling
 * makes that request fail with a normal, showable error.
 */
export function ReauthProvider({ onLogout, children }: { onLogout: () => void; children: React.ReactNode }) {
  const [pending, setPending] = useState<{ resolve: (ok: boolean) => void } | null>(null);

  useEffect(() => onReauthRequired(() => new Promise<boolean>((resolve) => setPending({ resolve }))), []);

  const finish = (ok: boolean) => {
    pending?.resolve(ok);
    setPending(null);
  };

  return (
    <>
      {children}
      {pending && (
        <ReauthDialog
          onDone={finish}
          onLogout={() => {
            finish(false);
            onLogout();
          }}
        />
      )}
    </>
  );
}

function ReauthDialog({ onDone, onLogout }: { onDone: (ok: boolean) => void; onLogout: () => void }) {
  const [needs, setNeeds] = useState<ReauthNeeds | null>(null);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [mustSignIn, setMustSignIn] = useState(false);
  const pwRef = useRef<HTMLInputElement>(null);
  const codeRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api
      .reauthNeeds()
      .then((n) => {
        setNeeds(n);
        if (!n.password && !n.code) setMustSignIn(true);
        requestAnimationFrame(() => (n.password ? pwRef.current : codeRef.current)?.focus());
      })
      .catch((err) => setError(errorText(err, "Couldn't check how to confirm it's you.")));
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!needs || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.reauth({
        ...(needs.password ? { password } : {}),
        ...(needs.code ? { code } : {}),
      });
      setPassword("");
      onDone(true);
      return;
    } catch (err) {
      const detail = err instanceof ApiError ? err.detail : null;
      if (err instanceof ApiError && err.status === 409) {
        setMustSignIn(true);
      } else if (err instanceof ApiError && err.status === 401 && detail === "wrong password") {
        setPassword("");
        setError("That password isn't right.");
        pwRef.current?.focus();
      } else if (err instanceof ApiError && err.status === 401 && detail === "wrong code") {
        setCode("");
        setError(
          recovery
            ? "That recovery code didn't work. Check it and try again."
            : "That code didn't work. Check your authenticator app and try again.",
        );
        codeRef.current?.focus();
      } else if (err instanceof ApiError && err.status === 429) {
        setError("Too many failed attempts. Try again in 15 minutes.");
      } else {
        setError(errorText(err, "Couldn't confirm it's you. Please try again."));
      }
    }
    setBusy(false);
  };

  const ready =
    !!needs && (!needs.password || password.length > 0) && (!needs.code || codeComplete(code, recovery));

  return (
    <Dialog
      title="Confirm it's you"
      layer="top"
      onClose={() => onDone(false)}
      description={
        mustSignIn
          ? undefined
          : needs?.password && needs.code
            ? "For your security, enter your password and a code from your authenticator app to continue."
            : needs?.code
              ? "For your security, enter a code from your authenticator app to continue."
              : "For your security, enter your password to continue."
      }
    >
      {mustSignIn ? (
        <div className="space-y-4">
          <p role="alert" className="text-sm text-slate-600">
            To confirm it&apos;s you, sign out and sign in again. Then try that again.
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={onLogout} className={btnPrimary} data-autofocus>
              Sign out
            </button>
            <button type="button" onClick={() => onDone(false)} className={btn}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <form onSubmit={submit} className="space-y-4">
          {!needs && !error && (
            <p role="status" className="text-sm text-slate-500">
              Loading…
            </p>
          )}
          {needs?.password && (
            <label className="block text-sm">
              <span className="mb-1 block text-slate-600">Password</span>
              <input
                ref={pwRef}
                type="password"
                required
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className={input}
              />
            </label>
          )}
          {needs?.code && (
            <CodeField
              id="reauth-code"
              value={code}
              onChange={setCode}
              recovery={recovery}
              onRecoveryChange={setRecovery}
              inputRef={codeRef}
            />
          )}
          {error && <ErrorBox>{error}</ErrorBox>}
          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={!ready || busy} className={btnPrimary}>
              {busy ? "Checking…" : "Confirm"}
            </button>
            <button type="button" onClick={() => onDone(false)} className={btn}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

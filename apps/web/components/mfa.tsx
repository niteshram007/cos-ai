"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, errorText, type MfaSetup } from "@cos/api-client";
import { ErrorBox, btn, btnPrimary, input } from "@cos/ui";

// --- code entry ---------------------------------------------------------------------------

/** Keep only what the field accepts: 6 digits, or a recovery code grouped as XXXX-XXXX-XXXX-XXXX. */
export function normaliseCode(raw: string, recovery: boolean): string {
  if (!recovery) return raw.replace(/\D/g, "").slice(0, 6);
  const chars = raw.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 16);
  return (chars.match(/.{1,4}/g) ?? []).join("-");
}

export function codeComplete(value: string, recovery: boolean): boolean {
  return recovery ? value.replace(/-/g, "").length === 16 : /^\d{6}$/.test(value);
}

/** "That code didn't work…" style message for a failed code check. */
export function codeErrorText(err: unknown, recovery: boolean): string {
  if (err instanceof ApiError && err.status === 401)
    return recovery
      ? "That recovery code didn't work. Check it and try again. Each code works only once."
      : "That code didn't work. Check your authenticator app and try again.";
  if (err instanceof ApiError && err.status === 429) return "Too many failed attempts. Try again in 15 minutes.";
  return errorText(err, "Something went wrong. Please try again.");
}

/**
 * The 6-digit code field (numeric keyboard, one-time-code autofill) with an optional switch to a
 * recovery code. Controlled: the parent keeps `value` and `recovery`.
 */
export function CodeField({
  id,
  value,
  onChange,
  recovery = false,
  onRecoveryChange,
  inputRef,
  autoFocus = false,
  disabled = false,
  label = "6-digit code",
  className = input,
  labelClassName = "mb-1 block text-sm text-slate-600",
  hint = true,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  recovery?: boolean;
  /** Omit to hide the "Use a recovery code" switch. */
  onRecoveryChange?: (recovery: boolean) => void;
  inputRef?: React.RefObject<HTMLInputElement | null>;
  autoFocus?: boolean;
  disabled?: boolean;
  label?: string;
  className?: string;
  labelClassName?: string;
  hint?: boolean;
}) {
  const own = useRef<HTMLInputElement>(null);
  const ref = inputRef ?? own;
  const hintId = `${id}-hint`;

  useEffect(() => {
    if (autoFocus) ref.current?.focus();
  }, [autoFocus, ref]);

  return (
    <div>
      <label htmlFor={id} className={labelClassName}>
        {recovery ? "Recovery code" : label}
      </label>
      <input
        ref={ref}
        id={id}
        name={recovery ? "recovery-code" : "one-time-code"}
        type="text"
        required
        disabled={disabled}
        value={value}
        onChange={(e) => onChange(normaliseCode(e.target.value, recovery))}
        inputMode={recovery ? "text" : "numeric"}
        autoComplete={recovery ? "off" : "one-time-code"}
        autoCapitalize={recovery ? "characters" : "off"}
        autoCorrect="off"
        spellCheck={false}
        pattern={recovery ? "[A-Za-z0-9]{4}(-?[A-Za-z0-9]{4}){3}" : "[0-9]{6}"}
        maxLength={recovery ? 19 : 6}
        placeholder={recovery ? "XXXX-XXXX-XXXX-XXXX" : "123456"}
        aria-describedby={hint ? hintId : undefined}
        data-autofocus={autoFocus || undefined}
        className={`${className} font-mono tracking-[0.2em] ${recovery ? "" : "max-w-[12rem] text-center text-lg"}`}
      />
      {hint && (
        <p id={hintId} className="mt-1 text-xs text-slate-500">
          {recovery
            ? "One of the codes you saved when you turned on two-step verification. Each works once."
            : "Open your authenticator app and enter the 6-digit code it shows for Chief of Staff."}
        </p>
      )}
      {onRecoveryChange && (
        <button
          type="button"
          onClick={() => {
            onChange("");
            onRecoveryChange(!recovery);
            requestAnimationFrame(() => ref.current?.focus());
          }}
          className="mt-1.5 text-[13px] font-medium text-brand-700 hover:underline"
        >
          {recovery ? "Use a code from the app instead" : "Use a recovery code"}
        </button>
      )}
    </div>
  );
}

// --- copy and download --------------------------------------------------------------------

/** Copy text, falling back to a hidden textarea where the async clipboard isn't available (plain http). */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    /* fall through */
  }
  const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.append(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch {
    return false;
  } finally {
    active?.focus();
  }
}

export function CopyButton({ text, label = "Copy", className = btn }: { text: string; label?: string; className?: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  useEffect(() => {
    if (state === "idle") return;
    const t = setTimeout(() => setState("idle"), 2500);
    return () => clearTimeout(t);
  }, [state]);
  return (
    <>
      <button type="button" onClick={async () => setState((await copyText(text)) ? "copied" : "failed")} className={className}>
        {state === "copied" ? "Copied" : label}
      </button>
      <span role="status" className="sr-only">
        {state === "copied" ? "Copied to the clipboard." : state === "failed" ? "Couldn't copy. Select the text and copy it yourself." : ""}
      </span>
    </>
  );
}

function downloadText(filename: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// --- recovery codes -----------------------------------------------------------------------

/** Shows freshly made recovery codes once; the user must confirm they saved them to continue. */
export function RecoveryCodes({
  codes,
  email,
  onDone,
  doneLabel = "Continue",
}: {
  codes: string[];
  email: string;
  onDone: () => void;
  doneLabel?: string;
}) {
  const [saved, setSaved] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);

  const asText = [
    `Chief of Staff recovery codes for ${email}`,
    `Made ${new Date().toLocaleString()}`,
    "",
    "Use one of these to sign in if you can't get a code from your authenticator app.",
    "Each code works once. Keep them somewhere safe.",
    "",
    ...codes,
    "",
  ].join("\n");

  return (
    <div>
      <h3 ref={heading} tabIndex={-1} className="text-[15px] font-semibold text-slate-900 focus:outline-none">
        Save your recovery codes
      </h3>
      <p className="mt-1 text-sm text-slate-500">
        If you lose your phone, sign in with one of these instead of a code from the app. Each works once.{" "}
        <span className="font-medium text-slate-700">They won&apos;t be shown again.</span>
      </p>
      <ol
        aria-label="Recovery codes"
        className="mt-3 grid grid-cols-1 gap-x-4 gap-y-1.5 rounded-md border border-line bg-slate-50 p-3 font-mono text-[13.5px] tracking-wide text-slate-900 select-all sm:grid-cols-2"
      >
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ol>
      <div className="mt-3 flex flex-wrap gap-2">
        <CopyButton text={codes.join("\n")} label="Copy" />
        <button type="button" className={btn} onClick={() => downloadText("cos-ai-recovery-codes.txt", asText)}>
          Download .txt
        </button>
      </div>
      <label className="mt-4 flex items-start gap-2 text-sm text-slate-700">
        <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} className="mt-0.5 h-4 w-4 accent-brand-600" />
        I&apos;ve saved them somewhere safe
      </label>
      <div className="mt-4">
        <button type="button" disabled={!saved} onClick={onDone} className={btnPrimary}>
          {doneLabel}
        </button>
      </div>
    </div>
  );
}

// --- set-up -------------------------------------------------------------------------------

const groupSecret = (secret: string) => (secret.replace(/\s/g, "").match(/.{1,4}/g) ?? []).join(" ");

/**
 * Set up an authenticator app: QR code (or the key to type in), confirm with a code, then show the
 * recovery codes once. `onPhase("codes")` tells a host dialog to stop being dismissable.
 */
export function MfaSetupFlow({
  email,
  onDone,
  onCancel,
  onPhase,
}: {
  email: string;
  onDone: () => void;
  onCancel?: () => void;
  onPhase?: (phase: "setup" | "codes") => void;
}) {
  const [setup, setSetup] = useState<MfaSetup | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [alreadyOn, setAlreadyOn] = useState(false);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const codeRef = useRef<HTMLInputElement>(null);

  const start = useCallback(
    () =>
      api
        .mfaSetup()
        .then((s) => {
          setLoadError(null);
          setSetup(s);
          setCode("");
          requestAnimationFrame(() => codeRef.current?.focus());
        })
        .catch((err) => {
          if (err instanceof ApiError && err.status === 409) setAlreadyOn(true);
          else setLoadError(errorText(err, "Couldn't start setting up two-step verification."));
        }),
    [],
  );

  useEffect(() => {
    void start();
  }, [start]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!codeComplete(code, false) || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await api.mfaEnable(code);
      setCodes(r.recovery_codes);
      onPhase?.("codes");
    } catch (err) {
      setCode("");
      if (err instanceof ApiError && err.status === 410) {
        setNotice("Setting up took too long, so here's a new QR code. Remove the old Chief of Staff entry from your app, scan this one, and enter the new code.");
        setSetup(null);
        await start();
      } else if (err instanceof ApiError && err.status === 409) {
        setAlreadyOn(true);
      } else {
        setError(
          err instanceof ApiError && err.status === 401
            ? "That code didn't work. Make sure your phone's clock is set automatically, then enter the newest code."
            : codeErrorText(err, false),
        );
        codeRef.current?.focus();
      }
    } finally {
      setBusy(false);
    }
  };

  if (codes) return <RecoveryCodes codes={codes} email={email} onDone={onDone} />;

  if (alreadyOn)
    return (
      <div className="space-y-3">
        <p role="status" className="text-sm text-slate-600">
          Two-step verification is already on for this account.
        </p>
        <button type="button" onClick={onDone} className={btnPrimary} data-autofocus>
          Continue
        </button>
      </div>
    );

  return (
    <form onSubmit={submit} className="space-y-4">
      <ol className="space-y-4 text-sm text-slate-700">
        <li>
          <span className="font-medium text-slate-900">1. Get an authenticator app.</span> Microsoft Authenticator, Google
          Authenticator, 1Password or any similar app on your phone works.
        </li>
        <li>
          <span className="font-medium text-slate-900">2. Scan this QR code with the app.</span>
          <div className="mt-2 flex flex-col items-start gap-3 sm:flex-row sm:items-center">
            <div className="flex h-44 w-44 shrink-0 items-center justify-center rounded-md border border-line bg-white p-2">
              {setup ? (
                // eslint-disable-next-line @next/next/no-img-element -- an inline SVG from the API, shown as a data: image
                <img
                  src={`data:image/svg+xml;utf8,${encodeURIComponent(setup.qr_svg)}`}
                  alt="QR code to add Chief of Staff to your authenticator app"
                  className="h-full w-full"
                />
              ) : loadError ? null : (
                <span className="text-xs text-slate-400" role="status">
                  Loading…
                </span>
              )}
            </div>
            {setup && (
              <div className="min-w-0 text-[13px] text-slate-500">
                Can&apos;t scan it? Add an account in the app and enter this key:
                <div className="mt-1.5 flex flex-wrap items-center gap-2">
                  <code className="rounded-lg border border-line bg-slate-50 px-2 py-1 font-mono text-[13px] tracking-wide break-all text-slate-900 select-all">
                    {groupSecret(setup.secret)}
                  </code>
                  <CopyButton text={setup.secret} label="Copy key" />
                </div>
              </div>
            )}
          </div>
        </li>
        <li>
          <span className="font-medium text-slate-900">3. Enter the 6-digit code the app shows.</span>
          <div className="mt-2">
            <CodeField id="mfa-setup-code" value={code} onChange={setCode} inputRef={codeRef} disabled={!setup} hint={false} label="Code from the app" />
          </div>
        </li>
      </ol>
      <div aria-live="polite">
        {notice && <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">{notice}</p>}
      </div>
      {loadError && (
        <div className="space-y-2">
          <ErrorBox>{loadError}</ErrorBox>
          <button
            type="button"
            className={btn}
            onClick={() => {
              setLoadError(null);
              void start();
            }}
          >
            Try again
          </button>
        </div>
      )}
      {error && <ErrorBox>{error}</ErrorBox>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={!setup || busy || !codeComplete(code, false)} className={btnPrimary}>
          {busy ? "Checking…" : "Turn on"}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} className={btn}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}

/**
 * A short form asking for a current code (or a recovery code) before a sensitive change. `action`
 * throws on failure; wrong codes and lockouts are shown in the form.
 */
export function CodeConfirmForm({
  id,
  submitLabel,
  busyLabel = "Checking…",
  danger = false,
  action,
  onCancel,
}: {
  id: string;
  submitLabel: string;
  busyLabel?: string;
  danger?: boolean;
  action: (code: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ref = useRef<HTMLInputElement>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!codeComplete(code, recovery) || busy) return;
    setBusy(true);
    setError(null);
    try {
      await action(code);
    } catch (err) {
      setCode("");
      setError(err instanceof ApiError && err.status === 409 ? errorText(err) : codeErrorText(err, recovery));
      ref.current?.focus();
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-4">
      <CodeField id={id} value={code} onChange={setCode} recovery={recovery} onRecoveryChange={setRecovery} inputRef={ref} autoFocus />
      {error && <ErrorBox>{error}</ErrorBox>}
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          disabled={busy || !codeComplete(code, recovery)}
          className={danger ? "rounded-lg bg-rose-600 px-3.5 py-1.5 text-sm font-medium text-white transition hover:bg-rose-700 disabled:opacity-40" : btnPrimary}
        >
          {busy ? busyLabel : submitLabel}
        </button>
        <button type="button" onClick={onCancel} className={btn}>
          Cancel
        </button>
      </div>
    </form>
  );
}

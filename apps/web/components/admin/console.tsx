"use client";

import { useCallback, useEffect, useState } from "react";
import {
  api,
  errorText,
  type AdminDevice,
  type AdminPersonAllowance,
  type AllowanceRequest,
} from "@cos/api-client";
import { Badge, ErrorBox, btn, btnPrimary, fmtAgo, input } from "@cos/ui";
import { Dialog } from "@/components/Dialog";

export const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2 });
export const num = new Intl.NumberFormat("en-US");
const fieldLabel = "mb-1 block text-slate-600";

export const KIND_LABELS = {
  chat: "Chat",
  meetings: "Meeting notes",
  reports: "Reports",
  background: "Background",
} as const;

export const ACTION_LABELS: Record<string, string> = {
  "admin.access_invited": "Invited",
  "admin.access_updated": "Changed access",
  "admin.access_suspended": "Suspended",
  "admin.invite_withdrawn": "Withdrew invite",
  "admin.ai_model_set": "Changed AI model",
  "admin.ai_endpoint_created": "Added a model endpoint",
  "admin.ai_endpoint_updated": "Changed a model endpoint",
  "admin.ai_endpoint_deleted": "Deleted a model endpoint",
  "admin.ai_request_approved": "Approved an AI model request",
  "admin.ai_request_rejected": "Rejected an AI model request",
  "admin.settings_changed": "Changed organisation settings",
  "admin.device_revoked": "Revoked a device",
  "admin.signed_out": "Signed someone out everywhere",
  "admin.recording_retried": "Retried a recording",
  "allowance.changed": "Changed an AI limit",
  "allowance.topup": "Added AI allowance",
  "allowance.requested": "Asked for more AI allowance",
  "allowance.request_approved": "Approved a request for more AI allowance",
  "allowance.request_declined": "Declined a request for more AI allowance",
  ai_model_set: "Changed their AI model",
  ai_model_changed: "Changed their AI model",
  ai_model_requested: "Asked for a different AI model",
  ai_model_request_cancelled: "Withdrew their AI model request",
  "auth.mfa_enabled": "Turned on two-step verification",
  "auth.mfa_disabled": "Turned off two-step verification",
  "auth.mfa_recovery_regenerated": "Made new recovery codes",
  "auth.recovery_code_used": "Signed in with a recovery code",
  "auth.sign_in": "Signed in",
  "device.paired": "Paired a device",
  "device.revoked": "Revoked a device",
  "task.stop_all": "Stopped all tasks",
};

export const monthLabel = (m: string) =>
  new Date(`${m}-01T00:00:00Z`).toLocaleDateString([], { month: "long", year: "numeric", timeZone: "UTC" });

/** Spent against a limit: grey, amber from 80%, red at the limit. */
export function LimitBar({ spent, cap, compact = false }: { spent: number; cap: number | null | undefined; compact?: boolean }) {
  if (!cap) return <span className="text-xs text-slate-500">{usd.format(spent)} · no limit</span>;
  const pct = Math.min(100, (100 * spent) / cap);
  const tone = pct >= 100 ? "bg-rose-500" : pct >= 80 ? "bg-amber-500" : "bg-slate-400";
  return (
    <div className={compact ? "w-36" : "w-full"}>
      <div className="flex justify-between text-xs tabular-nums text-slate-600">
        <span>{usd.format(spent)}</span>
        <span className="text-slate-500">of {usd.format(cap)}</span>
      </div>
      <div
        className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100"
        role="meter"
        aria-label="AI allowance used"
        aria-valuemin={0}
        aria-valuemax={cap}
        aria-valuenow={Math.round(spent * 100) / 100}
      >
        <div className={`h-full ${tone}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/** Spend per day as bars (UTC days of one month); hover or focus a bar for its figure. */
export function DailyBars({ month, daily }: { month: string; daily: { day: string; cost_usd: number }[] }) {
  const [y, m] = month.split("-").map(Number);
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const byDay = new Map(daily.map((d) => [d.day, d.cost_usd]));
  const values = Array.from({ length: days }, (_, i) => {
    const day = `${month}-${String(i + 1).padStart(2, "0")}`;
    return { day, value: byDay.get(day) ?? 0 };
  });
  const max = Math.max(...values.map((v) => v.value), 0.01);
  return (
    <figure>
      <div className="flex h-28 items-end gap-px" role="list" aria-label="Spend per day">
        {values.map((v, i) => (
          <div
            key={v.day}
            role="listitem"
            tabIndex={0}
            title={`${v.day}: ${usd.format(v.value)}`}
            aria-label={`${v.day}: ${usd.format(v.value)}`}
            className="group relative flex h-full flex-1 items-end focus:outline-none"
          >
            <div
              className="w-full rounded-t-sm bg-slate-700 group-hover:bg-brand-600 group-focus:bg-brand-600"
              style={{ height: v.value ? `${Math.max(2, (100 * v.value) / max)}%` : "0" }}
            />
            {(i === 0 || (i + 1) % 5 === 0) && (
              <span className="absolute -bottom-4 left-0 text-[10px] text-slate-400">{i + 1}</span>
            )}
          </div>
        ))}
      </div>
      <figcaption className="mt-5 text-[11px] text-slate-500">
        Per day (UTC), highest {usd.format(max === 0.01 ? 0 : max)}
      </figcaption>
    </figure>
  );
}

/** Download rows as a CSV file. */
export function downloadCsv(name: string, header: string[], rows: (string | number | null | undefined)[][]) {
  const cell = (v: string | number | null | undefined) => {
    const s = v === null || v === undefined ? "" : String(v);
    // A leading = + - @ would run as a formula in a spreadsheet.
    const safe = /^[=+\-@]/.test(s) && !/^-?\d/.test(s) ? `'${s}` : s;
    return /[",\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
  };
  const text = [header, ...rows].map((r) => r.map(cell).join(",")).join("\n");
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

/** Approve (this month only), raise the monthly limit, or decline a request for more. */
export function RequestDecision({
  request,
  who,
  onDone,
}: {
  request: AllowanceRequest;
  who: string;
  onDone: (message: string) => void;
}) {
  const [amount, setAmount] = useState(String(request.amount_usd));
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const decide = async (action: "topup" | "raise" | "decline") => {
    const value = Number(amount);
    if (action !== "decline" && !(value > 0)) {
      setError("Enter an amount above $0.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.adminDecideRequest(request.id, {
        action,
        amount_usd: action === "decline" ? null : value,
        note: note.trim() || null,
      });
      onDone(
        action === "decline"
          ? `Declined ${who}'s request.`
          : action === "topup"
            ? `${who} has ${usd.format(value)} more this month.`
            : `${who}'s monthly limit is now ${usd.format(value)}.`,
      );
    } catch (err) {
      setError(errorText(err, "Could not save the decision."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="rounded-md border border-amber-200 bg-amber-50/60 p-3 text-sm">
      <p>
        <span className="font-medium">{who}</span> asks for {usd.format(request.amount_usd)} more this month
        {request.created_at && <span className="text-slate-500"> · {fmtAgo(request.created_at)}</span>}
      </p>
      {request.reason && <p className="mt-1 text-slate-700">“{request.reason}”</p>}
      <div className="mt-2 flex flex-wrap items-end gap-2">
        <label className="text-xs">
          <span className={fieldLabel}>Amount (USD)</span>
          <input
            type="number"
            min={1}
            step={1}
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            className={`${input} w-24!`}
          />
        </label>
        <label className="min-w-40 flex-1 text-xs">
          <span className={fieldLabel}>Note to them (optional)</span>
          <input value={note} maxLength={300} onChange={(e) => setNote(e.target.value)} className={input} />
        </label>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        <button disabled={busy} onClick={() => void decide("topup")} className={btnPrimary}>
          Add for this month
        </button>
        <button
          disabled={busy}
          onClick={() => void decide("raise")}
          className={btn}
          title="Set this as their monthly limit from now on"
        >
          Make it their monthly limit
        </button>
        <button disabled={busy} onClick={() => void decide("decline")} className={`${btn} text-rose-700`}>
          Decline
        </button>
      </div>
      {error && (
        <div className="mt-2">
          <ErrorBox>{error}</ErrorBox>
        </div>
      )}
    </div>
  );
}

function LimitTab({ grantId, who, onChanged }: { grantId: string; who: string; onChanged: () => void }) {
  const [state, setState] = useState<AdminPersonAllowance | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [mode, setMode] = useState<"default" | "custom" | "none">("default");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [topup, setTopup] = useState("5");
  const [topupReason, setTopupReason] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api
      .adminPersonAllowance(grantId)
      .then((s) => {
        setState(s);
        setMode(s.source ?? "default");
        setAmount(s.source === "custom" ? String(s.base_usd ?? "") : "");
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load the limit.")));
  }, [grantId]);
  useEffect(load, [load]);

  const run = async (what: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await what();
      setNotice(done);
      load();
      onChanged();
    } catch (err) {
      setError(errorText(err, "Could not save."));
    } finally {
      setBusy(false);
    }
  };

  if (!state) return error ? <ErrorBox>{error}</ErrorBox> : <p className="text-sm text-slate-500">Loading…</p>;
  if (state.cap_usd === undefined || state.cap_usd === null)
    return <p className="text-sm text-slate-500">{who} hasn&apos;t signed in yet, so there is no spend to limit.</p>;
  const pending = state.requests.find((r) => r.status === "pending");
  return (
    <div className="grid gap-4 text-sm">
      <div>
        <LimitBar spent={state.spent_usd} cap={state.cap_usd} />
        <p className="mt-1 text-xs text-slate-500">
          {state.source === "none"
            ? "No limit."
            : `${state.source === "custom" ? "Personal" : "Organisation"} limit ${usd.format(state.base_usd ?? 0)} a month${
                state.topup_usd ? ` + ${usd.format(state.topup_usd)} added this month` : ""
              }. Renews ${new Date(state.renews_on).toLocaleDateString([], { day: "numeric", month: "short" })}.`}{" "}
          Counts chat, reports and background work on the organisation&apos;s key; meeting notes aren&apos;t limited.
        </p>
      </div>
      {pending && (
        <RequestDecision
          request={pending}
          who={who}
          onDone={(m) => {
            setNotice(m);
            load();
            onChanged();
          }}
        />
      )}
      <form
        className="grid gap-2 rounded-md border border-line p-3"
        onSubmit={(e) => {
          e.preventDefault();
          void run(
            () =>
              api.adminSetLimit(grantId, {
                mode,
                amount_usd: mode === "custom" ? Number(amount) : null,
                reason: reason.trim() || null,
              }),
            "Monthly limit saved.",
          );
        }}
      >
        <h3 className="font-medium text-slate-800">Monthly limit</h3>
        <div className="flex flex-wrap items-end gap-2">
          <label>
            <span className={fieldLabel}>Limit</span>
            <select value={mode} onChange={(e) => setMode(e.target.value as typeof mode)} className={`${input} w-auto!`}>
              <option value="default">The organisation&apos;s limit</option>
              <option value="custom">A personal limit</option>
              <option value="none">No limit</option>
            </select>
          </label>
          {mode === "custom" && (
            <label>
              <span className={fieldLabel}>USD a month</span>
              <input
                type="number"
                min={1}
                max={10000}
                step={1}
                required
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                className={`${input} w-28!`}
                data-autofocus
              />
            </label>
          )}
          <label className="min-w-40 flex-1">
            <span className={fieldLabel}>Reason (optional)</span>
            <input value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} className={input} />
          </label>
          <button type="submit" disabled={busy} className={btnPrimary}>
            Save
          </button>
        </div>
      </form>
      {state.source !== "none" && (
        <form
          className="grid gap-2 rounded-md border border-line p-3"
          onSubmit={(e) => {
            e.preventDefault();
            void run(
              () => api.adminAddTopup(grantId, { amount_usd: Number(topup), reason: topupReason.trim() || null }),
              `Added ${usd.format(Number(topup))} for this month.`,
            );
          }}
        >
          <h3 className="font-medium text-slate-800">Add for this month only</h3>
          <div className="flex flex-wrap items-end gap-2">
            <label>
              <span className={fieldLabel}>USD</span>
              <input
                type="number"
                min={1}
                max={1000}
                step={1}
                required
                value={topup}
                onChange={(e) => setTopup(e.target.value)}
                className={`${input} w-24!`}
              />
            </label>
            <label className="min-w-40 flex-1">
              <span className={fieldLabel}>Reason (optional)</span>
              <input value={topupReason} maxLength={300} onChange={(e) => setTopupReason(e.target.value)} className={input} />
            </label>
            <button type="submit" disabled={busy || !(Number(topup) > 0)} className={btn}>
              Add
            </button>
          </div>
          {state.topups.length > 0 && (
            <ul className="text-xs text-slate-600">
              {state.topups.map((t) => (
                <li key={t.created_at}>
                  +{usd.format(t.amount_usd)} · {fmtAgo(t.created_at)}
                  {t.reason && ` · ${t.reason}`}
                </li>
              ))}
            </ul>
          )}
        </form>
      )}
      {state.requests.some((r) => r.status !== "pending") && (
        <div>
          <h3 className="mb-1 font-medium text-slate-800">Earlier requests</h3>
          <ul className="text-xs text-slate-600">
            {state.requests
              .filter((r) => r.status !== "pending")
              .map((r) => (
                <li key={r.id}>
                  {monthLabel(r.month.slice(0, 7))}: asked {usd.format(r.amount_usd)} ·{" "}
                  {r.status === "declined"
                    ? "declined"
                    : r.decision === "raise"
                      ? `limit raised to ${usd.format(r.granted_usd ?? 0)}`
                      : `${usd.format(r.granted_usd ?? 0)} added`}
                </li>
              ))}
          </ul>
        </div>
      )}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-2 text-emerald-800">
          {notice}
        </div>
      )}
      {error && <ErrorBox>{error}</ErrorBox>}
    </div>
  );
}

function DevicesTab({ grantId, who, isMe }: { grantId: string; who: string; isMe: boolean }) {
  const [devices, setDevices] = useState<AdminDevice[] | null>(null);
  const [sessions, setSessions] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    api
      .adminPersonDevices(grantId)
      .then((r) => {
        setDevices(r.devices);
        setSessions(r.sessions);
      })
      .catch((err) => setError(errorText(err, "Could not load devices.")));
  }, [grantId]);
  useEffect(load, [load]);

  const act = async (what: () => Promise<string>) => {
    setBusy(true);
    setError(null);
    try {
      setNotice(await what());
      load();
    } catch (err) {
      setError(errorText(err, "Could not do that."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="grid gap-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span>
          {sessions} sign-in session{sessions === 1 ? "" : "s"} open
        </span>
        {!isMe && (
          <button
            disabled={busy || sessions === 0}
            onClick={() => {
              if (window.confirm(`Sign ${who} out everywhere? Their paired devices stay paired.`))
                void act(async () => `${(await api.adminSignOutEverywhere(grantId)).sessions} session(s) signed out.`);
            }}
            className={btn}
          >
            Sign out everywhere
          </button>
        )}
      </div>
      {!devices && !error && <p className="text-slate-500">Loading…</p>}
      {devices && devices.length === 0 && <p className="text-slate-500">No paired devices.</p>}
      <ul className="divide-y divide-line">
        {devices?.map((d) => (
          <li key={d.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
            <div>
              <div className="flex items-center gap-2">
                <span className="font-medium">{d.name}</span>
                <Badge tone={d.status === "active" ? "good" : "neutral"}>{d.status}</Badge>
              </div>
              <div className="text-xs text-slate-500">
                {d.platform} {d.kind}
                {d.app_version && ` · ${d.app_version}`} · last seen {fmtAgo(d.last_seen_at)}
              </div>
            </div>
            {d.status === "active" && (
              <button
                disabled={busy}
                onClick={() => {
                  if (window.confirm(`Revoke ${d.name}? It stops working until it is paired again.`))
                    void act(async () => {
                      await api.adminRevokeDevice(d.id);
                      return `${d.name} is revoked.`;
                    });
                }}
                className={`${btn} text-rose-700`}
              >
                Revoke
              </button>
            )}
          </li>
        ))}
      </ul>
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-2 text-emerald-800">
          {notice}
        </div>
      )}
      {error && <ErrorBox>{error}</ErrorBox>}
    </div>
  );
}

/** One person: AI limit and top-ups, devices and sessions, and a link to their activity. */
export function PersonDialog({
  grantId,
  who,
  email,
  isMe,
  start = "limit",
  onClose,
  onChanged,
}: {
  grantId: string;
  who: string;
  email: string;
  isMe: boolean;
  start?: "limit" | "devices";
  onClose: () => void;
  onChanged: () => void;
}) {
  const [tab, setTab] = useState(start);
  return (
    <Dialog title={who} description={email} onClose={onClose} wide>
      <div role="tablist" aria-label="Sections" className="mb-4 flex gap-1 border-b border-line text-sm">
        {(
          [
            ["limit", "AI limit"],
            ["devices", "Devices & sessions"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            role="tab"
            aria-selected={tab === key}
            onClick={() => setTab(key)}
            className={`-mb-px border-b-2 px-3 py-2 ${
              tab === key ? "border-slate-900 font-medium text-slate-900" : "border-transparent text-slate-500 hover:text-slate-800"
            }`}
          >
            {label}
          </button>
        ))}
        <a
          href={`/app/admin/activity?user=${encodeURIComponent(email)}`}
          className="ml-auto px-3 py-2 text-slate-500 hover:text-slate-800"
        >
          Activity →
        </a>
      </div>
      {tab === "limit" ? (
        <LimitTab grantId={grantId} who={who} onChanged={onChanged} />
      ) : (
        <DevicesTab grantId={grantId} who={who} isMe={isMe} />
      )}
    </Dialog>
  );
}

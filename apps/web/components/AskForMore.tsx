"use client";

import { useState } from "react";
import { api, errorText, type AiAllowance } from "@cos/api-client";

const money = (n: number) => `$${n.toFixed(2).replace(/\.00$/, "")}`;

/**
 * "Ask for more" AI allowance this month: one request at a time, which an administrator approves
 * (for this month, or as a new monthly limit) or declines. Shows the waiting request instead.
 */
export function AskForMore({ allowance, onAsked, compact = false }: { allowance: AiAllowance; onAsked: () => void; compact?: boolean }) {
  const [open, setOpen] = useState(false);
  const [amount, setAmount] = useState("5");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const text = compact ? "text-[12px]" : "text-xs";

  if (allowance.cap_usd <= 0) return null;
  if (allowance.request)
    return (
      <p className={`${text} text-slate-500`}>
        You asked for {money(allowance.request.amount_usd)} more; waiting for an administrator.
      </p>
    );
  if (!open)
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={`${text} font-medium text-slate-700 underline-offset-2 hover:text-slate-900 hover:underline`}
      >
        Ask for more
      </button>
    );
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.askForMoreAllowance({ amount_usd: Number(amount), reason: reason.trim() || null });
      setOpen(false);
      onAsked();
    } catch (err) {
      setError(errorText(err, "Couldn't send the request."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className={`grid gap-1.5 ${text}`}>
      <label className="flex items-center gap-1.5 text-slate-600">
        <span>Extra this month: $</span>
        <input
          type="number"
          min={1}
          max={500}
          step={1}
          required
          autoFocus
          value={amount}
          onChange={(e) => setAmount(e.target.value)}
          className="w-16 rounded-md border border-slate-200 px-1.5 py-0.5 tabular-nums"
        />
      </label>
      <input
        value={reason}
        maxLength={500}
        onChange={(e) => setReason(e.target.value)}
        placeholder="What for? (optional)"
        aria-label="What for"
        className="rounded-md border border-slate-200 px-1.5 py-1"
      />
      <div className="flex gap-2">
        <button type="submit" disabled={busy || !(Number(amount) > 0)} className="rounded-md bg-slate-900 px-2 py-1 font-medium text-white disabled:opacity-40">
          {busy ? "Sending…" : "Send to an administrator"}
        </button>
        <button type="button" onClick={() => setOpen(false)} className="text-slate-500 hover:text-slate-800">
          Cancel
        </button>
      </div>
      {error && <p className="text-rose-700">{error}</p>}
    </form>
  );
}

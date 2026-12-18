"use client";

import { useEffect, useState } from "react";
import { api, errorText, type AdminUsage } from "@cos/api-client";
import { ErrorBox } from "@cos/ui";

const num = new Intl.NumberFormat("en-US");
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2 });

export default function UsagePage() {
  const [period, setPeriod] = useState<"today" | "month">("month");
  const [data, setData] = useState<AdminUsage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api
      .adminUsage(period)
      .then((d) => live && (setData(d), setError(null)))
      .catch((e) => live && setError(errorText(e, "Could not load usage.")));
    return () => {
      live = false;
    };
  }, [period]);

  const shown = data?.period === period ? data : null;
  const cap = shown?.allowance_usd ?? 0;
  const capped = period === "month" && cap > 0;
  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Usage</h1>
          <p className="mt-1 text-sm text-slate-600">
            AI tokens and estimated cost per person, {period === "today" ? "today" : "this month"} (UTC).
          </p>
        </div>
        <div role="group" aria-label="Period" className="flex overflow-hidden rounded-md border border-line-strong text-sm">
          {(["today", "month"] as const).map((p) => (
            <button
              key={p}
              aria-pressed={period === p}
              onClick={() => setPeriod(p)}
              className={`px-3 py-1.5 ${period === p ? "bg-slate-900 text-white" : "bg-white text-slate-700 hover:bg-slate-50"}`}
            >
              {p === "today" ? "Today" : "This month"}
            </button>
          ))}
        </div>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {shown && (
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-4">
          {[
            ["Estimated cost", usd.format(shown.totals.cost_usd)],
            ["Replies", num.format(shown.totals.replies)],
            ["Input tokens", num.format(shown.totals.input_tokens)],
            ["Output tokens", num.format(shown.totals.output_tokens)],
          ].map(([label, value]) => (
            <div key={label} className="bg-white px-4 py-3">
              <dt className="text-[12px] text-slate-500">{label}</dt>
              <dd className="mt-0.5 text-lg font-semibold tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      <div className="overflow-x-auto rounded-lg border border-line bg-white">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-line bg-slate-50 text-[12px] text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Person</th>
              <th className="px-4 py-2 text-right font-medium">Replies</th>
              <th className="px-4 py-2 text-right font-medium">Input tokens</th>
              <th className="px-4 py-2 text-right font-medium">Output tokens</th>
              <th className="px-4 py-2 text-right font-medium">Background</th>
              <th className="px-4 py-2 text-right font-medium">Estimated cost</th>
              {capped && <th className="px-4 py-2 text-right font-medium">Allowance used</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {!shown && !error && (
              <tr>
                <td colSpan={capped ? 7 : 6} className="px-4 py-6 text-slate-500">
                  Loading…
                </td>
              </tr>
            )}
            {shown && shown.people.length === 0 && (
              <tr>
                <td colSpan={capped ? 7 : 6} className="px-4 py-6 text-slate-500">
                  No AI usage in this period.
                </td>
              </tr>
            )}
            {shown?.people.map((p) => (
              <tr key={p.principal_id}>
                <td className="px-4 py-2.5">
                  <div className="font-medium text-slate-800">{p.name ?? p.email ?? "Unknown"}</div>
                  {p.name && p.email && <div className="text-[12px] text-slate-500">{p.email}</div>}
                </td>
                <td className="px-4 py-2.5 text-right tabular-nums">{num.format(p.replies)}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{num.format(p.input_tokens)}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{num.format(p.output_tokens)}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{usd.format(p.background_cost_usd)}</td>
                <td className="px-4 py-2.5 text-right font-medium tabular-nums">{usd.format(p.cost_usd)}</td>
                {capped && (
                  <td
                    className={`px-4 py-2.5 text-right tabular-nums ${(p.allowance_spent_usd ?? 0) >= cap ? "font-medium text-rose-700" : ""}`}
                  >
                    {usd.format(p.allowance_spent_usd ?? 0)} of {usd.format(cap)}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-[12px] text-slate-500">
        Background is work the assistant does on its own (focus, reminders). Costs are estimates from list prices.
        {capped &&
          ` Each person may spend ${usd.format(cap)} a month on the organisation's key (chat, reports, background); at that point chat pauses until the 1st. Their own Claude key or a model endpoint isn't counted.`}
      </p>
    </div>
  );
}

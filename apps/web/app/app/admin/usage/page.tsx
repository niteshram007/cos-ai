"use client";

import { useEffect, useState } from "react";
import { api, errorText, type AdminUsageHistory } from "@cos/api-client";
import { Card, ErrorBox, btn, input } from "@cos/ui";
import { DailyBars, KIND_LABELS, LimitBar, downloadCsv, monthLabel, num, usd } from "@/components/admin/console";

const KINDS = Object.keys(KIND_LABELS) as (keyof typeof KIND_LABELS)[];

export default function UsagePage() {
  const [month, setMonth] = useState<string | undefined>(undefined);
  const [data, setData] = useState<AdminUsageHistory | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    api
      .adminUsageHistory(month)
      .then((d) => live && (setData(d), setError(null)))
      .catch((e) => live && setError(errorText(e, "Could not load usage.")));
    return () => {
      live = false;
    };
  }, [month]);

  const shown = data && (!month || data.month === month) ? data : null;
  const exportCsv = () => {
    if (!shown) return;
    downloadCsv(
      `ai-usage-${shown.month}.csv`,
      ["Name", "Email", "Replies", "Input tokens", "Output tokens", ...KINDS.map((k) => `${KIND_LABELS[k]} (USD)`), "Total (USD)", "On the organisation's key (USD)"],
      shown.people.map((p) => [
        p.name,
        p.email,
        p.replies,
        p.input_tokens,
        p.output_tokens,
        ...KINDS.map((k) => p.parts[k].toFixed(4)),
        p.cost_usd.toFixed(4),
        p.org_key_cost_usd.toFixed(4),
      ]),
    );
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Usage</h1>
          <p className="mt-1 text-sm text-slate-600">AI tokens and estimated cost per person and per kind of work (UTC months).</p>
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="Month"
            value={month ?? data?.months[0] ?? ""}
            onChange={(e) => setMonth(e.target.value)}
            className={`${input} w-auto!`}
          >
            {(data?.months ?? []).map((m) => (
              <option key={m} value={m}>
                {monthLabel(m)}
              </option>
            ))}
          </select>
          <button onClick={exportCsv} disabled={!shown || shown.people.length === 0} className={btn}>
            Export CSV
          </button>
        </div>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {!shown && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {shown && (
        <>
          <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-4">
            {[
              ["Estimated cost", usd.format(shown.totals.cost_usd)],
              ["On the organisation's key", usd.format(shown.totals.org_key_cost_usd)],
              ["Input tokens", num.format(shown.totals.input_tokens)],
              ["Output tokens", num.format(shown.totals.output_tokens)],
            ].map(([label, value]) => (
              <div key={label} className="bg-white px-4 py-3">
                <dt className="text-[12px] text-slate-500">{label}</dt>
                <dd className="mt-0.5 text-lg font-semibold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          <div className="grid gap-6 lg:grid-cols-[3fr_2fr]">
            <Card title={`Per day, ${monthLabel(shown.month)}`}>
              <DailyBars month={shown.month} daily={shown.totals.daily} />
              <dl className="mt-4 grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
                {KINDS.map((k) => (
                  <div key={k}>
                    <dt className="text-[12px] text-slate-500">{KIND_LABELS[k]}</dt>
                    <dd className="tabular-nums">{usd.format(shown.totals.parts[k] ?? 0)}</dd>
                  </div>
                ))}
              </dl>
            </Card>
            <Card title="By model">
              {shown.totals.by_model.length === 0 && <p className="text-sm text-slate-500">No AI usage this month.</p>}
              <table className="w-full text-sm">
                <tbody className="divide-y divide-line">
                  {shown.totals.by_model.map((m) => (
                    <tr key={m.model}>
                      <td className="py-1.5 pr-2">{m.model}</td>
                      <td className="py-1.5 text-right text-xs text-slate-500 tabular-nums">
                        {m.input_tokens + m.output_tokens > 0 ? `${num.format(m.input_tokens + m.output_tokens)} tokens` : ""}
                      </td>
                      <td className="py-1.5 pl-2 text-right tabular-nums">{usd.format(m.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>
          <div className="overflow-x-auto rounded-lg border border-line bg-white">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-line bg-slate-50 text-[12px] text-slate-500">
                <tr>
                  <th className="px-4 py-2 font-medium">Person</th>
                  <th className="px-4 py-2 text-right font-medium">Replies</th>
                  {KINDS.map((k) => (
                    <th key={k} className="px-4 py-2 text-right font-medium">
                      {KIND_LABELS[k]}
                    </th>
                  ))}
                  <th className="px-4 py-2 text-right font-medium">Total</th>
                  {shown.current && <th className="px-4 py-2 font-medium">Limit this month</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {shown.people.length === 0 && (
                  <tr>
                    <td colSpan={KINDS.length + 4} className="px-4 py-6 text-slate-500">
                      No AI usage in {monthLabel(shown.month)}.
                    </td>
                  </tr>
                )}
                {shown.people.map((p) => (
                  <tr key={p.principal_id}>
                    <td className="px-4 py-2.5">
                      <div className="font-medium text-slate-800">{p.name ?? p.email ?? "Removed person"}</div>
                      {p.name && p.email && <div className="text-[12px] text-slate-500">{p.email}</div>}
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums">{num.format(p.replies)}</td>
                    {KINDS.map((k) => (
                      <td key={k} className="px-4 py-2.5 text-right tabular-nums">
                        {p.parts[k] ? usd.format(p.parts[k]) : "–"}
                      </td>
                    ))}
                    <td className="px-4 py-2.5 text-right font-medium tabular-nums">{usd.format(p.cost_usd)}</td>
                    {shown.current && (
                      <td className="px-4 py-2.5">
                        {p.allowance && p.allowance.cap_usd !== null ? (
                          <LimitBar spent={p.allowance.spent_usd} cap={p.allowance.cap_usd} compact />
                        ) : (
                          <span className="text-xs text-slate-400">–</span>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[12px] text-slate-500">
            Background is work the assistant does on its own (focus, reminders). Costs are estimates from list prices. Limits
            count chat, reports and background work on the organisation&apos;s key; meeting notes, a person&apos;s own
            Claude key and model endpoints aren&apos;t counted.
          </p>
        </>
      )}
    </div>
  );
}

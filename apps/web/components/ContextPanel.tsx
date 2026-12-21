"use client";

import { useEffect } from "react";
import Link from "next/link";
import type { RouteTier } from "@cos/api-client";
import { useWorkspace } from "@/components/Workspace";
import { IconChevronRight, IconX } from "@/components/icons";
import { AskForMore } from "@/components/AskForMore";

export const TIER_LABEL: Record<RouteTier, string> = {
  local: "Instant",
  light: "Quick",
  standard: "Standard",
  deep: "Deep",
};
export function fmtCost(usd: number): string {
  if (usd === 0) return "$0.00";
  if (usd < 0.01) return "<$0.01";
  return `$${usd.toFixed(2)}`;
}

export function fmtTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}K`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

function Section({ title, action, children }: { title: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="border-b border-line px-4 py-4 last:border-b-0">
      <div className="mb-2.5 flex items-center justify-between gap-2">
        <h2 className="text-[13px] font-medium text-slate-500">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

function MoreLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <Link href={href} className="inline-flex items-center gap-0.5 text-[12px] text-slate-500 transition hover:text-slate-900">
      {children}
      <IconChevronRight className="h-3.5 w-3.5" />
    </Link>
  );
}

const SPEND_REFRESH_MS = 60_000;

function money(usd: number): string {
  return `$${usd.toFixed(2)}`;
}

/** What the AI has cost this person, in dollars: this month and today, by kind, and the monthly
 * allowance on the organisation's key. */
function AiSpend() {
  const { usage, reloadUsage } = useWorkspace();
  useEffect(() => {
    reloadUsage();
    const t = setInterval(reloadUsage, SPEND_REFRESH_MS);
    return () => clearInterval(t);
  }, [reloadUsage]);
  if (!usage) return <p className="text-[13px] text-slate-400">Loading…</p>;
  const parts = usage.month_parts;
  const a = usage.allowance;
  const tokens = usage.month.input_tokens + usage.month.output_tokens + usage.month.cache_read_tokens;
  const breakdown = parts
    ? (
        [
          ["Chat", parts.chat],
          ["Meeting notes", parts.meetings],
          ["Reports", parts.reports],
          ["Background", parts.background],
        ] as const
      ).filter(([, v]) => v > 0)
    : [];
  return (
    <div className="space-y-2.5 text-[13px]">
      <div className="flex items-baseline justify-between">
        <span className="text-slate-600">This month</span>
        <span className="text-[15px] font-semibold tabular-nums text-slate-900">{fmtCost(usage.month.cost_usd)}</span>
      </div>
      <div className="flex items-baseline justify-between">
        <span className="text-slate-600">Today</span>
        <span className="tabular-nums text-slate-800">{fmtCost(usage.today.cost_usd)}</span>
      </div>
      {breakdown.length > 0 && (
        <ul className="space-y-0.5 border-t border-line pt-2 text-[12px] text-slate-500">
          {breakdown.map(([label, v]) => (
            <li key={label} className="flex justify-between">
              <span>{label}</span>
              <span className="tabular-nums">{fmtCost(v)}</span>
            </li>
          ))}
        </ul>
      )}
      {tokens > 0 && <p className="text-[12px] text-slate-500">{fmtTokens(tokens)} tokens this month</p>}
      {a && a.cap_usd > 0 && (
        <div className="border-t border-line pt-2">
          <div className="mb-1 flex justify-between text-[12px] text-slate-600">
            <span>Monthly allowance</span>
            <span className="tabular-nums">
              {money(a.spent_usd)} of {money(a.cap_usd)}
            </span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-label="Monthly AI allowance used" aria-valuemin={0} aria-valuemax={a.cap_usd} aria-valuenow={Number(a.spent_usd.toFixed(2))}>
            <div
              className={`h-full rounded-full ${a.reached ? "bg-amber-500" : "bg-slate-700"}`}
              style={{ width: `${Math.min(100, (a.spent_usd / a.cap_usd) * 100)}%` }}
            />
          </div>
          {a.reached && <p className="mt-1 text-[12px] text-amber-700">Allowance used: chat pauses until it renews.</p>}
          {(a.reached || (a.percent ?? 0) >= 50 || a.request) && (
            <div className="mt-1.5">
              <AskForMore allowance={a} onAsked={reloadUsage} compact />
            </div>
          )}
        </div>
      )}
      <p className="text-[11px] leading-snug text-slate-400">Estimated from Anthropic&apos;s prices. Meeting notes don&apos;t count toward the allowance.</p>
    </div>
  );
}

export function ContextPanel({ onClose }: { onClose: () => void }) {
  const ws = useWorkspace();
  const approvals = ws.approvals.length;

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-12 shrink-0 items-center justify-between px-4">
        <span className="text-[14px] font-medium text-slate-800">Context</span>
        <button
          onClick={onClose}
          aria-label="Close context panel"
          className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-500 transition hover:bg-black/[0.05] hover:text-slate-800"
        >
          <IconX className="h-4 w-4" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <Section title="Waiting for you">
          {approvals === 0 ? (
            <p className="text-[13px] text-slate-500">Nothing needs your approval.</p>
          ) : (
            <ul className="space-y-2 text-[13px]">
              {ws.approvals.slice(0, 5).map((a) => (
                <li key={a.id} className="truncate text-slate-700">
                  {a.summary}
                </li>
              ))}
              {approvals > 5 && <li className="text-[12px] text-slate-500">and {approvals - 5} more</li>}
            </ul>
          )}
        </Section>

        <Section title="AI spend" action={<MoreLink href="/app/settings">Details</MoreLink>}>
          <AiSpend />
        </Section>

        <Section title="Memory" action={<MoreLink href="/app/memory">Open</MoreLink>}>
          <p className="text-[13px] text-slate-700">
            {ws.briefing ? (
              <>
                <span className="font-medium text-slate-900">{ws.briefing.memory_count}</span> thing{ws.briefing.memory_count === 1 ? "" : "s"} remembered
              </>
            ) : (
              <span className="text-slate-400">Loading…</span>
            )}
          </p>
        </Section>

      </div>
    </div>
  );
}

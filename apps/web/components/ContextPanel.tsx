"use client";

import Link from "next/link";
import type { RouteTier, Usage } from "@cos/api-client";
import { fmtAgo } from "@cos/ui";
import { useWorkspace } from "@/components/Workspace";
import { IconChevronRight, IconX } from "@/components/icons";

export const TIER_LABEL: Record<RouteTier, string> = {
  local: "Instant",
  light: "Quick",
  standard: "Standard",
  deep: "Deep",
};
const TIER_COLOR: Record<RouteTier, string> = {
  local: "bg-emerald-400",
  light: "bg-sky-400",
  standard: "bg-brand-500",
  deep: "bg-amber-400",
};
const TIERS: RouteTier[] = ["local", "light", "standard", "deep"];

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

function UsageBlock({ usage }: { usage: Usage }) {
  const replies = TIERS.reduce((n, t) => n + (usage.by_tier[t] ?? 0), 0);
  const tokens = usage.input_tokens + usage.output_tokens;
  return (
    <>
      <div className="flex items-baseline justify-between">
        <span className="text-[15px] font-medium text-slate-900">{fmtCost(usage.cost_usd)}</span>
        <span className="text-[12px] text-slate-500">
          {fmtTokens(tokens)} tokens · {usage.requests} request{usage.requests === 1 ? "" : "s"}
        </span>
      </div>
      <div className="mt-2.5 flex h-1.5 overflow-hidden rounded-full bg-slate-100" aria-hidden="true">
        {replies > 0 &&
          TIERS.map((t) =>
            usage.by_tier[t] ? <span key={t} className={TIER_COLOR[t]} style={{ width: `${(usage.by_tier[t] / replies) * 100}%` }} /> : null,
          )}
      </div>
      <ul className="mt-2.5 space-y-1.5">
        {TIERS.map((t) => (
          <li key={t} className="flex items-center gap-2 text-[13px]">
            <span className={`h-2 w-2 rounded-[3px] ${TIER_COLOR[t]}`} aria-hidden="true" />
            <span className="text-slate-600">{TIER_LABEL[t]}</span>
            <span className="ml-auto tabular-nums text-slate-800">{usage.by_tier[t] ?? 0}</span>
          </li>
        ))}
      </ul>
      {usage.cache_read_tokens > 0 && (
        <p className="mt-2 text-[12px] text-slate-500">{fmtTokens(usage.cache_read_tokens)} tokens served from cache</p>
      )}
    </>
  );
}

/** The right-hand context column: situation, memory, usage and the latest report. */
export function ContextPanel({ onClose }: { onClose: () => void }) {
  const ws = useWorkspace();
  const sit = ws.briefing?.situation;
  const online = sit?.devices.filter((d) => d.online).length ?? 0;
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
        <Section title="Situation">
          {!sit ? (
            <p className="text-[13px] text-slate-400">Loading…</p>
          ) : (
            <ul className="space-y-2 text-[13px]">
              {sit.devices.length === 0 && (
                <li className="flex items-center justify-between text-slate-600">
                  No devices paired <MoreLink href="/app/devices">Pair</MoreLink>
                </li>
              )}
              {sit.devices.map((d) => (
                <li key={d.id} className="flex items-center gap-2.5">
                  <span className={`h-2 w-2 shrink-0 rounded-full ${d.online ? "bg-emerald-500" : "bg-slate-300"}`} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate text-slate-800">{d.name}</span>
                  <span className={d.online ? "text-emerald-700" : "text-slate-400"}>{d.online ? "Online" : "Offline"}</span>
                </li>
              ))}
              {sit.devices.length > 1 && (
                <li className="text-[12px] text-slate-500">
                  {online} of {sit.devices.length} online
                </li>
              )}
              <li className="flex items-center justify-between pt-1">
                <span className="text-slate-700">Active tasks</span>
                <span className="tabular-nums text-slate-800">{sit.active_tasks.length}</span>
              </li>
              {sit.active_tasks.slice(0, 3).map((t) => (
                <li key={t.id} className="-mt-1 pl-3">
                  <Link href={`/app/tasks/${t.id}`} className="block truncate text-[12px] text-slate-500 hover:text-slate-800">
                    {t.title}
                  </Link>
                </li>
              ))}
              <li className="flex items-center justify-between">
                <span className="text-slate-700">Approvals waiting</span>
                <span className={`tabular-nums ${approvals ? "rounded-full bg-amber-100 px-1.5 font-medium text-amber-800" : "text-slate-800"}`}>{approvals}</span>
              </li>
            </ul>
          )}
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

        <Section title="Usage today">
          {ws.usage ? <UsageBlock usage={ws.usage.today} /> : <p className="text-[13px] text-slate-400">Not available</p>}
          {ws.usage && <p className="mt-3 text-[12px] text-slate-500">This month {fmtCost(ws.usage.month.cost_usd)}</p>}
        </Section>

        <Section title="Latest report" action={<MoreLink href="/app/reports">All</MoreLink>}>
          {ws.latestReport ? (
            <Link href={`/app/reports?id=${encodeURIComponent(ws.latestReport.id)}`} className="block rounded-lg border border-line bg-white p-3 transition hover:border-line-strong">
              <div className="truncate text-[13px] font-medium text-slate-900">{ws.latestReport.title}</div>
              <div className="mt-0.5 text-[12px] text-slate-500">{fmtAgo(ws.latestReport.created_at)}</div>
            </Link>
          ) : (
            <p className="text-[13px] text-slate-400">No reports yet. They arrive at 9 AM and 4 PM.</p>
          )}
        </Section>
      </div>
    </div>
  );
}

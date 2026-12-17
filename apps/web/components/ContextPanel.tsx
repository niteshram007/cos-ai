"use client";

import Link from "next/link";
import type { RouteTier } from "@cos/api-client";
import { useWorkspace } from "@/components/Workspace";
import { IconChevronRight, IconX } from "@/components/icons";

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

"use client";

import type { Commitment } from "@cos/api-client";
import { IconCheck, IconX } from "@/components/icons";
import { dueInfo, initials, STATUS_LABEL, type Group } from "../_lib/format";

const DUE_TONE = {
  overdue: "text-rose-700",
  soon: "text-amber-700",
  normal: "text-slate-700",
  muted: "text-slate-400",
} as const;

const SOURCE_SHORT: Record<string, string> = { mail: "Email", calendar: "Calendar", transcript: "Meeting", teams: "Teams", chat: "Teams chat" };

const GROUP_TONE = {
  bad: { text: "text-rose-700", dot: "bg-rose-500" },
  warn: { text: "text-amber-700", dot: "bg-amber-500" },
  neutral: { text: "text-slate-600", dot: "bg-slate-300" },
  muted: { text: "text-slate-500", dot: "bg-slate-300" },
} as const;

/** "You owe" / "Owed to you" as a small coloured tag. */
export function DirectionTag({ c }: { c: Commitment }) {
  const mine = c.direction === "i_owe";
  return (
    <span
      className={`inline-flex shrink-0 items-center rounded px-1.5 py-px text-[11px] font-medium ring-1 ring-inset ${
        mine ? "bg-brand-50 text-brand-700 ring-brand-200" : "bg-emerald-50 text-emerald-700 ring-emerald-200"
      }`}
    >
      {mine ? "You owe" : "Owed to you"}
    </span>
  );
}

/** The counterparty's initials, or the closed state. */
export function Avatar({ c, size = "h-8 w-8 text-[11px]" }: { c: Commitment; size?: string }) {
  if (c.status === "done") {
    return (
      <span aria-hidden="true" className={`flex shrink-0 items-center justify-center rounded-full bg-emerald-500 text-white ${size}`}>
        <IconCheck className="h-4 w-4" />
      </span>
    );
  }
  if (c.status === "dismissed") {
    return (
      <span aria-hidden="true" className={`flex shrink-0 items-center justify-center rounded-full bg-slate-100 text-slate-400 ${size}`}>
        <IconX className="h-3.5 w-3.5" />
      </span>
    );
  }
  return (
    <span
      aria-hidden="true"
      className={`flex shrink-0 items-center justify-center rounded-full font-semibold ${size} ${
        c.direction === "i_owe" ? "bg-brand-100 text-brand-800" : "bg-emerald-100 text-emerald-800"
      }`}
    >
      {initials(c.counterparty)}
    </span>
  );
}

function ListRow({ c, active, today, onSelect }: { c: Commitment; active: boolean; today: string; onSelect: (id: string) => void }) {
  const due = dueInfo(c, today);
  const open = c.status === "open";
  const from = c.meeting ? "Meeting" : c.source ? (SOURCE_SHORT[c.source.source] ?? null) : null;
  return (
    <li>
      <button
        type="button"
        onClick={() => onSelect(c.id)}
        aria-current={active ? "true" : undefined}
        className={`relative flex w-full items-start gap-3 px-4 py-3 text-left transition ${active ? "bg-brand-50/80" : "hover:bg-slate-50"}`}
      >
        {active && <span aria-hidden="true" className="absolute inset-y-0 left-0 w-[3px] bg-brand-600" />}
        <Avatar c={c} />
        <span className="min-w-0 flex-1">
          <span className={`line-clamp-2 text-[13.5px] leading-snug ${open ? "text-slate-900" : "text-slate-500"} ${c.status === "done" ? "line-through decoration-slate-300" : ""}`}>
            {c.description}
          </span>
          <span className="mt-1.5 flex min-w-0 items-center gap-1.5 text-[12px] text-slate-500">
            <DirectionTag c={c} />
            <span className="truncate">{c.counterparty ?? (c.direction === "i_owe" ? "Recipient not known" : "Person not known")}</span>
            {from && (
              <>
                <span aria-hidden="true" className="text-slate-300">
                  ·
                </span>
                <span className="shrink-0">{from}</span>
              </>
            )}
          </span>
        </span>
        <span className="flex w-[5.75rem] shrink-0 flex-col items-end gap-0.5 pt-px text-right">
          {due ? (
            <>
              <span className={`text-[12.5px] font-medium whitespace-nowrap tabular-nums ${DUE_TONE[due.tone]}`}>{due.date}</span>
              {due.hint && <span className={`text-[11px] whitespace-nowrap ${due.tone === "overdue" ? "text-rose-600" : "text-slate-400"}`}>{due.hint}</span>}
            </>
          ) : (
            <span className="text-[12px] text-slate-400">No due date</span>
          )}
          {!open && (
            <span
              className={`mt-0.5 rounded-full px-1.5 py-px text-[10.5px] font-medium ring-1 ring-inset ${
                c.status === "done" ? "bg-emerald-50 text-emerald-700 ring-emerald-200" : "bg-slate-50 text-slate-500 ring-slate-200"
              }`}
            >
              {STATUS_LABEL[c.status]}
            </span>
          )}
        </span>
      </button>
    </li>
  );
}

/** The list in sections (urgency or person), each with a count. */
export function GroupedList({
  groups,
  selectedId,
  today,
  onSelect,
}: {
  groups: Group[];
  selectedId: string | null;
  today: string;
  onSelect: (id: string) => void;
}) {
  return (
    <div>
      {groups.map((g) => {
        const t = GROUP_TONE[g.tone];
        return (
          <section key={g.key} aria-label={g.label || undefined}>
            {g.label && (
              <h3 className="flex items-center gap-2 border-y border-line bg-slate-50/80 px-4 py-1.5 text-[11.5px] font-semibold tracking-wide uppercase first:border-t-0">
                <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${t.dot}`} />
                <span className={`truncate ${t.text}`}>{g.label}</span>
                <span className="ml-auto rounded-full bg-white px-1.5 text-[11px] font-medium text-slate-500 tabular-nums ring-1 ring-line">
                  {g.items.length}
                </span>
              </h3>
            )}
            <ul className="divide-y divide-line">
              {g.items.map((c) => (
                <ListRow key={c.id} c={c} active={c.id === selectedId} today={today} onSelect={onSelect} />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

export function ListSkeleton() {
  return (
    <div className="divide-y divide-line" aria-hidden="true">
      {Array.from({ length: 5 }, (_, i) => (
        <div key={i} className="flex animate-pulse items-start gap-3 px-4 py-3.5">
          <span className="h-8 w-8 shrink-0 rounded-full bg-slate-100" />
          <span className="flex-1 space-y-2 pt-0.5">
            <span className="block h-3 w-4/5 rounded bg-slate-100" />
            <span className="block h-3 w-2/5 rounded bg-slate-100" />
          </span>
          <span className="h-3 w-14 rounded bg-slate-100" />
        </div>
      ))}
    </div>
  );
}

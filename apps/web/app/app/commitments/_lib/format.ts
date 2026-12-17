import type { Commitment } from "@cos/api-client";

export type SortKey = "overdue" | "due" | "counterparty";

export const STATUS_LABEL: Record<Commitment["status"], string> = { open: "Open", done: "Done", dismissed: "Dismissed" };

export const ORIGIN_LABEL: Record<string, string> = {
  extracted: "Found in a message",
  meeting: "From a meeting",
  manual: "Added by you",
};

export const SOURCE_LABEL: Record<string, string> = {
  mail: "Email",
  calendar: "Calendar event",
  transcript: "Meeting transcript",
  teams: "Teams message",
  chat: "Teams chat",
};

const asDate = (d: string) => new Date(d.length === 10 ? `${d}T12:00:00` : d);

export const fmtDate = (d: string) => asDate(d).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", year: "numeric" });
export const fmtDateTime = (iso: string) =>
  new Date(iso).toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

/** "Fri 19 Dec" (with the year when it isn't this year's). */
export function shortDate(d: string, today: string): string {
  const sameYear = d.slice(0, 4) === today.slice(0, 4);
  return asDate(d).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", ...(sameYear ? {} : { year: "numeric" }) });
}

export function counterpartyLine(c: Commitment): string {
  if (c.direction === "i_owe") return c.counterparty ? `You owe ${c.counterparty}` : "You owe this";
  return c.counterparty ? `${c.counterparty} owes you` : "Owed to you";
}

export function isOverdue(c: Commitment, today: string): boolean {
  return c.status === "open" && !!c.due_date && c.due_date < today;
}

/** Whole days from `today` to `due` (both YYYY-MM-DD; negative when past). */
export function daysUntil(due: string, today: string): number {
  return Math.round((Date.parse(due.slice(0, 10)) - Date.parse(today)) / 86_400_000);
}

export type DueTone = "overdue" | "soon" | "normal" | "muted";

/** The due date as the list shows it: the date, a relative hint and how urgent it reads. */
export function dueInfo(c: Commitment, today: string): { date: string; hint: string; tone: DueTone } | null {
  if (!c.due_date) return null;
  const date = shortDate(c.due_date, today);
  if (c.status !== "open") return { date, hint: "", tone: "muted" };
  const n = daysUntil(c.due_date, today);
  if (n < 0) return { date, hint: n === -1 ? "1 day overdue" : `${-n} days overdue`, tone: "overdue" };
  if (n === 0) return { date: "Today", hint: "Due today", tone: "soon" };
  if (n === 1) return { date: "Tomorrow", hint: "Due tomorrow", tone: "soon" };
  return { date, hint: n <= 7 ? `In ${n} days` : "", tone: n <= 2 ? "soon" : "normal" };
}

export function sortItems(items: Commitment[], key: SortKey, today: string): Commitment[] {
  const due = (c: Commitment) => c.due_date ?? "9999-12-31";
  const byDue = (a: Commitment, b: Commitment) => due(a).localeCompare(due(b)) || b.created_at.localeCompare(a.created_at);
  const out = [...items];
  if (key === "counterparty") {
    out.sort((a, b) => (a.counterparty ?? "￿").localeCompare(b.counterparty ?? "￿") || byDue(a, b));
  } else if (key === "due") {
    out.sort(byDue);
  } else {
    // Open before closed, overdue first, then by due date.
    const rank = (c: Commitment) => (c.status !== "open" ? 2 : isOverdue(c, today) ? 0 : 1);
    out.sort((a, b) => rank(a) - rank(b) || byDue(a, b));
  }
  return out;
}

export type Group = { key: string; label: string; tone: "bad" | "warn" | "neutral" | "muted"; items: Commitment[] };

function bucket(c: Commitment, today: string): Omit<Group, "items"> {
  if (c.status === "done") return { key: "done", label: "Done", tone: "muted" };
  if (c.status === "dismissed") return { key: "dismissed", label: "Dismissed", tone: "muted" };
  if (!c.due_date) return { key: "none", label: "No due date", tone: "neutral" };
  const n = daysUntil(c.due_date, today);
  if (n < 0) return { key: "overdue", label: "Overdue", tone: "bad" };
  if (n <= 2) return { key: "soon", label: "Due soon", tone: "warn" };
  if (n <= 7) return { key: "week", label: "Next 7 days", tone: "neutral" };
  return { key: "later", label: "Later", tone: "neutral" };
}

/** Sections for the list. "Overdue first" groups by urgency, "Person" by counterparty; "Due
 * date" is one list in date order. Items keep the order `sortItems` gave them. */
export function groupItems(items: Commitment[], key: SortKey, today: string): Group[] {
  if (key === "due") return [{ key: "all", label: "", tone: "neutral", items }];
  const groups = new Map<string, Group>();
  for (const c of items) {
    const g =
      key === "counterparty"
        ? { key: `p:${c.counterparty ?? ""}`, label: c.counterparty ?? "No person named", tone: "neutral" as const }
        : bucket(c, today);
    const existing = groups.get(g.key);
    if (existing) existing.items.push(c);
    else groups.set(g.key, { ...g, items: [c] });
  }
  if (key === "counterparty") return [...groups.values()];
  const order = ["overdue", "soon", "week", "later", "none", "done", "dismissed"];
  return order.flatMap((k) => groups.get(k) ?? []);
}

export function initials(name: string | null): string {
  if (!name) return "?";
  const parts = name.replace(/[^\p{L}\s]/gu, " ").trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() || "?";
}

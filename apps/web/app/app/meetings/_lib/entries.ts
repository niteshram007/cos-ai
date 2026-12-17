import type { MeetingSummary, SharedReportSummary } from "@cos/api-client";

/** One block on the calendar: a meeting of mine (possibly also shared with me by a colleague
 * who recorded it), or a meeting a colleague shared that isn't in my own calendar. */
export type Entry =
  | { kind: "own"; key: string; start: Date; end: Date; allDay: boolean; m: MeetingSummary; shares: SharedReportSummary[] }
  | { kind: "shared"; key: string; start: Date; end: Date; allDay: false; s: SharedReportSummary };

const norm = (s: string | null | undefined) => (s ?? "").trim().toLowerCase();

function endOf(start: Date, end: string | null | undefined, minutes = 30): Date {
  const e = end ? new Date(end) : null;
  return e && e > start ? e : new Date(start.getTime() + minutes * 60_000);
}

/** Merge my meetings with the ones shared with me. A shared meeting I also attended (same start
 * and subject: shares only go to attendees) is shown once, on my own entry. */
export function buildEntries(meetings: MeetingSummary[], shared: SharedReportSummary[]): Entry[] {
  const own: Entry[] = meetings.map((m) => {
    const start = new Date(m.start);
    return { kind: "own", key: m.id, start, end: endOf(start, m.end), allDay: !!m.is_all_day, m, shares: [] };
  });
  const out: Entry[] = [...own];
  for (const s of shared) {
    const start = new Date(s.start);
    const mine = own.find(
      (e): e is Extract<Entry, { kind: "own" }> =>
        e.kind === "own" && e.start.getTime() === start.getTime() && norm(e.m.subject) === norm(s.subject),
    );
    if (mine) mine.shares.push(s);
    else out.push({ kind: "shared", key: `shared-${s.id}`, start, end: endOf(start, s.end, 60), allDay: false, s });
  }
  return out.sort((a, b) => a.start.getTime() - b.start.getTime() || b.end.getTime() - a.end.getTime());
}

export function entryTitle(e: Entry): string {
  const subject = e.kind === "own" ? e.m.subject : e.s.subject;
  return subject?.trim() || "(no title)";
}

export function isCancelled(e: Entry): boolean {
  return e.kind === "own" && !!e.m.is_cancelled;
}

/** Side-by-side layout for overlapping blocks within one day: each entry gets a column and the
 * number of columns of its overlap group (like Outlook and Teams). */
export function layoutDay<T extends { start: Date; end: Date }>(items: T[]): { item: T; col: number; cols: number }[] {
  const sorted = [...items].sort((a, b) => a.start.getTime() - b.start.getTime() || b.end.getTime() - a.end.getTime());
  const out: { item: T; col: number; cols: number }[] = [];
  let group: { item: T; col: number; cols: number }[] = [];
  let colEnds: number[] = [];
  let groupEnd = -Infinity;
  const flush = () => {
    for (const g of group) g.cols = colEnds.length;
    out.push(...group);
    group = [];
    colEnds = [];
  };
  for (const item of sorted) {
    const s = item.start.getTime();
    if (s >= groupEnd && group.length) flush();
    let col = colEnds.findIndex((end) => end <= s);
    if (col === -1) {
      col = colEnds.length;
      colEnds.push(item.end.getTime());
    } else colEnds[col] = item.end.getTime();
    group.push({ item, col, cols: 1 });
    groupEnd = Math.max(group.length > 1 ? groupEnd : -Infinity, item.end.getTime());
  }
  flush();
  return out;
}

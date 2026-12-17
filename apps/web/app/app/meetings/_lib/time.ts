// Local-time calendar arithmetic for the meetings calendar (no library: weeks start on Monday,
// like Outlook and Teams in most of our locales).

export type View = "day" | "workweek" | "week";

export const DAY_MS = 86_400_000;

export function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

export function addDays(d: Date, n: number): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
}

/** Monday of the week containing `d`. */
export function startOfWeek(d: Date): Date {
  const day = (d.getDay() + 6) % 7; // Monday = 0
  return addDays(startOfDay(d), -day);
}

export function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

/** The days shown for a view around `anchor`. */
export function visibleDays(view: View, anchor: Date): Date[] {
  if (view === "day") return [startOfDay(anchor)];
  const monday = startOfWeek(anchor);
  return Array.from({ length: view === "week" ? 7 : 5 }, (_, i) => addDays(monday, i));
}

/** Where "previous"/"next" go from `anchor`. */
export function step(view: View, anchor: Date, dir: -1 | 1): Date {
  if (view === "day") return addDays(anchor, dir);
  return addDays(startOfWeek(anchor), 7 * dir);
}

/** "15 – 19 December 2026", "29 December 2026 – 2 January 2027", "Wednesday, 17 December 2026". */
export function rangeLabel(days: Date[]): string {
  const first = days[0];
  const last = days[days.length - 1];
  if (days.length === 1) {
    return first.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  }
  const full: Intl.DateTimeFormatOptions = { day: "numeric", month: "long", year: "numeric" };
  if (first.getFullYear() !== last.getFullYear()) {
    return `${first.toLocaleDateString([], full)} – ${last.toLocaleDateString([], full)}`;
  }
  if (first.getMonth() !== last.getMonth()) {
    return `${first.toLocaleDateString([], { day: "numeric", month: "long" })} – ${last.toLocaleDateString([], full)}`;
  }
  return `${first.getDate()} – ${last.toLocaleDateString([], full)}`;
}

export function fmtClock(d: Date): string {
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** "09:00 – 10:30" (with the other day's date when it ends on another day). */
export function timeRange(start: Date, end: Date): string {
  const tail = sameDay(start, end) || end.getTime() - start.getTime() <= 0
    ? fmtClock(end)
    : `${end.toLocaleDateString([], { day: "numeric", month: "short" })} ${fmtClock(end)}`;
  return `${fmtClock(start)} – ${tail}`;
}

/** "45 min", "1 h", "1 h 30 min". */
export function durationLabel(start: Date, end: Date): string {
  const m = Math.max(0, Math.round((end.getTime() - start.getTime()) / 60_000));
  if (m < 60) return `${m} min`;
  return m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m / 60} h`;
}

export function longDate(d: Date): string {
  return d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}

/** Whether the viewer's locale writes times on a 12-hour clock. */
export function uses12h(): boolean {
  return new Intl.DateTimeFormat([], { hour: "numeric" }).resolvedOptions().hour12 ?? false;
}

/** Hour gutter label on one line: "9 AM" (12-hour locales) or "09:00". */
export function hourLabel(h: number, h12 = uses12h()): string {
  if (h12) return `${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`;
  return `${String(h).padStart(2, "0")}:00`;
}

function clock12(d: Date, period: boolean): string {
  const h = d.getHours();
  const m = d.getMinutes();
  const base = `${h % 12 || 12}${m ? `:${String(m).padStart(2, "0")}` : ""}`;
  return period ? `${base} ${h < 12 ? "AM" : "PM"}` : base;
}

/** Compact clock for calendar blocks: "9:30 AM", "4 PM" or "16:00". */
export function shortClock(d: Date, h12 = uses12h()): string {
  return h12 ? clock12(d, true) : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

/** Compact range for calendar blocks: "3:30 – 4 PM", "11 AM – 12:30 PM", "15:30 – 16:00". */
export function shortRange(start: Date, end: Date, h12 = uses12h()): string {
  if (!sameDay(start, end) && end.getTime() - start.getTime() > 0) {
    return `${shortClock(start, h12)} – ${end.toLocaleDateString([], { day: "numeric", month: "short" })} ${shortClock(end, h12)}`;
  }
  if (!h12) return `${shortClock(start, false)} – ${shortClock(end, false)}`;
  const samePeriod = start.getHours() < 12 === end.getHours() < 12;
  return `${clock12(start, !samePeriod)} – ${clock12(end, true)}`;
}

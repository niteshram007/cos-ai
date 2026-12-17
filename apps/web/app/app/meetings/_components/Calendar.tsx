"use client";

import { useEffect, useRef } from "react";
import { IconMic, IconToday } from "@/components/icons";
import { entryTitle, isCancelled, layoutDay, type Entry } from "../_lib/entries";
import { addDays, hourLabel, sameDay, shortClock, shortRange, timeRange, uses12h } from "../_lib/time";
import { whereLabel } from "./sections";

const HOUR_PX = 60;
const GUTTER = "4.5rem";
/** Working hours, left unshaded in the grid (like Outlook's work-day band). */
const WORK_START = 8;
const WORK_END = 18;

function where(e: Entry): string | null {
  return e.kind === "own" ? whereLabel(e.m) : null;
}

/** "Shared by Ravi Kumar" for meetings (or notes) a colleague shared. */
function sharedBy(e: Entry): string | null {
  if (e.kind === "shared") return `Shared by ${e.s.owner}`;
  return e.shares.length ? `Notes shared by ${e.shares.map((s) => s.owner).join(", ")}` : null;
}

function isTentative(e: Entry): boolean {
  if (e.kind !== "own") return false;
  return ["tentative", "free"].includes((e.m.show_as ?? "").toLowerCase()) || (e.m.response ?? "").toLowerCase() === "tentativelyaccepted";
}

function isDeclined(e: Entry): boolean {
  return e.kind === "own" && (e.m.response ?? "").toLowerCase() === "declined";
}

/** Small labels on a block: its state first, then what the assistant has for it. */
function badges(e: Entry, now: Date): string[] {
  if (e.kind === "shared") return ["Shared", ...(e.s.has_digest ? ["Notes"] : []), ...(e.s.include_transcript ? ["Transcript"] : [])];
  const out: string[] = [];
  if (isCancelled(e)) out.push("Cancelled");
  else if (isDeclined(e)) out.push("Declined");
  else if (isTentative(e)) out.push("Tentative");
  if (e.m.source === "adhoc_meeting") out.push("Recorded");
  if (e.m.transcript_status === "available") out.push("Transcript");
  else if (e.m.transcript_status === "pending") out.push("Transcribing");
  if (e.m.has_digest || e.shares.some((s) => s.has_digest)) out.push("Notes");
  else if (e.m.has_prep && e.end > now) out.push("Prep");
  return out;
}

type Tone = { block: string; bar: string; sub: string; badge: string };

function tone(e: Entry, selected: boolean, now: Date): Tone {
  if (selected) {
    return {
      block: "border-brand-700 bg-brand-600 text-white shadow-md",
      bar: "bg-brand-800",
      sub: "text-white/85",
      badge: "bg-white/20 text-white ring-white/30",
    };
  }
  if (isCancelled(e)) {
    return {
      block: "border-rose-200 bg-rose-50 text-rose-900",
      bar: "bg-rose-400",
      sub: "text-rose-800/80",
      badge: "bg-white text-rose-700 ring-rose-200",
    };
  }
  if (isDeclined(e)) {
    return {
      block: "border-slate-200 bg-white text-slate-500",
      bar: "bg-slate-300",
      sub: "text-slate-500",
      badge: "bg-slate-50 text-slate-600 ring-slate-200",
    };
  }
  if (e.kind === "shared") {
    return {
      block: "border-slate-300 bg-slate-100 text-slate-800",
      bar: "bg-slate-500",
      sub: "text-slate-600",
      badge: "bg-white text-slate-700 ring-slate-300",
    };
  }
  const past = e.end <= now;
  if (isTentative(e)) {
    return {
      block: `border-dashed border-brand-300 bg-white ${past ? "text-slate-500" : "text-slate-800"}`,
      bar: past ? "bg-brand-200" : "bg-brand-400",
      sub: "text-slate-500",
      badge: "bg-brand-50 text-brand-700 ring-brand-200",
    };
  }
  if (past) {
    return {
      block: "border-brand-100 bg-brand-50 text-slate-600",
      bar: "bg-brand-300",
      sub: "text-slate-500",
      badge: "bg-white text-brand-700 ring-brand-200",
    };
  }
  return {
    block: "border-brand-200 bg-brand-100 text-brand-900",
    bar: "bg-brand-600",
    sub: "text-brand-900/75",
    badge: "bg-white/80 text-brand-800 ring-brand-200",
  };
}

function aria(e: Entry, now: Date): string {
  const states = badges(e, now).filter((b) => b !== "Shared");
  return [entryTitle(e), e.allDay ? "All day" : timeRange(e.start, e.end), where(e), sharedBy(e), ...states].filter(Boolean).join(", ");
}

function Badges({ items, className }: { items: string[]; className: string }) {
  return (
    <span className="flex flex-wrap gap-1 overflow-hidden">
      {items.map((b) => (
        <span key={b} className={`rounded-[3px] px-1 py-px text-[10px] leading-none font-medium whitespace-nowrap ring-1 ring-inset ${className}`}>
          {b}
        </span>
      ))}
    </span>
  );
}

/** Time zone shown above the hour gutter, as in Outlook ("GMT+5:30"). */
function zoneLabel(at: Date): string {
  try {
    return new Intl.DateTimeFormat([], { timeZoneName: "short" }).formatToParts(at).find((p) => p.type === "timeZoneName")?.value ?? "";
  } catch {
    return "";
  }
}

/** A meeting block in the time grid, sized to its duration. */
function Block({
  e,
  start,
  end,
  dayStart,
  col,
  cols,
  now,
  selected,
  onOpen,
}: {
  e: Entry;
  start: Date;
  end: Date;
  dayStart: number;
  col: number;
  cols: number;
  now: Date;
  selected: boolean;
  onOpen: (e: Entry) => void;
}) {
  const top = ((start.getTime() - dayStart) / 3_600_000) * HOUR_PX;
  const height = Math.max(22, ((end.getTime() - start.getTime()) / 3_600_000) * HOUR_PX - 2);
  const t = tone(e, selected, now);
  const cancelled = isCancelled(e);
  const tags = badges(e, now);
  const loc = where(e);
  const by = sharedBy(e);
  // Lines of ~15px that fit: title and time first, then badges, place and who shared it.
  const lines = Math.floor((height - 6) / 15);
  const compact = lines < 2;
  let rest = lines - 2;
  const showTags = tags.length > 0 && rest-- > 0;
  const showLoc = !!loc && rest-- > 0;
  const showBy = !!by && rest-- > 0;
  const titleLines = rest > 0 ? 2 : 1;
  const label = aria(e, now);
  return (
    <button
      type="button"
      onClick={() => onOpen(e)}
      aria-label={label}
      aria-pressed={selected}
      title={label}
      className={`absolute flex overflow-hidden rounded-md border border-l-0 text-left transition hover:z-[16] hover:shadow-md hover:brightness-[0.98] focus-visible:z-20 ${t.block}`}
      style={{
        top: top + 1,
        height,
        left: `calc(${col / cols} * (100% - 10px) + 2px)`,
        width: `calc((100% - 10px) / ${cols} - 2px)`,
        zIndex: selected ? 15 : 10,
      }}
    >
      <span aria-hidden="true" className={`w-[3px] shrink-0 ${t.bar}`} />
      {compact ? (
        <span className="flex min-w-0 flex-1 items-center gap-1 px-1.5 text-[11.5px] leading-tight">
          <span className={`truncate font-semibold ${cancelled ? "line-through" : ""}`}>{entryTitle(e)}</span>
          <span className={`shrink-0 ${t.sub}`}>{shortClock(start)}</span>
          {tags.includes("Transcript") && <IconMic className={`h-3 w-3 shrink-0 ${t.sub}`} />}
        </span>
      ) : (
        <span className="flex min-w-0 flex-1 flex-col gap-[3px] px-2 py-1 text-[12px] leading-[1.25]">
          <span className={`font-semibold break-words ${titleLines === 2 ? "line-clamp-2" : "truncate"} ${cancelled ? "line-through" : ""}`}>
            {entryTitle(e)}
          </span>
          <span className={`truncate text-[11px] tabular-nums ${t.sub}`}>{shortRange(e.start, e.end)}</span>
          {showLoc && <span className={`truncate text-[11px] ${t.sub}`}>{loc}</span>}
          {showBy && <span className={`truncate text-[11px] ${t.sub}`}>{by}</span>}
          {showTags && <Badges items={tags} className={t.badge} />}
        </span>
      )}
    </button>
  );
}

/** Week / work week / day grid: hours as rows, days as columns, meetings as blocks. */
export function WeekGrid({
  days,
  entries,
  now,
  selected,
  loading,
  empty,
  onOpen,
}: {
  days: Date[];
  entries: Entry[];
  now: Date;
  selected: string | null;
  loading: boolean;
  /** Shown over the grid when the range has no meetings. */
  empty: string | null;
  onOpen: (e: Entry) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const header = useRef<HTMLDivElement>(null);
  const scrolled = useRef<string | null>(null);
  const showsToday = days.some((d) => sameDay(d, now));
  const firstDay = days[0].getTime();
  const lastDay = addDays(days[days.length - 1], 1).getTime();

  const allDay = entries.filter((e) => e.allDay);
  const timed = entries.filter((e) => !e.allDay);

  // Open at the working day: 8 AM, or the first meeting if it starts earlier, or near the
  // current time when it would be out of sight. Once per range (and again when its meetings
  // arrive), not every minute as `now` ticks.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const mark = `${firstDay}/${days.length}/${loading ? 0 : 1}`;
    if (scrolled.current === mark) return;
    scrolled.current = mark;
    const starts = timed
      .filter((e) => e.start.getTime() >= firstDay && e.start.getTime() < lastDay)
      .map((e) => e.start.getHours() + e.start.getMinutes() / 60);
    let hour = Math.min(WORK_START, ...starts) - 0.5;
    const visible = (el.clientHeight - (header.current?.offsetHeight ?? 0)) / HOUR_PX;
    const nowHour = now.getHours() + now.getMinutes() / 60;
    // During the working day, keep the current time in sight (after hours, show the day itself).
    if (showsToday && nowHour <= WORK_END + 1 && nowHour > hour + visible - 1) hour = nowHour - 2;
    el.scrollTop = Math.max(0, Math.round(hour * HOUR_PX));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firstDay, days.length, loading]);

  const cols = `${GUTTER} repeat(${days.length}, minmax(0, 1fr))`;
  const h12 = uses12h();
  const nowMinutes = now.getHours() * 60 + now.getMinutes();
  const nowTop = (nowMinutes / 60) * HOUR_PX;
  const zone = zoneLabel(now);

  return (
    <div ref={scroller} className="relative h-[calc(100dvh-13.5rem)] min-h-[480px] overflow-y-auto overscroll-contain">
      {/* Day headers and the all-day row stay on top while the hours scroll (same scroll box, so
          the columns line up with the grid below whatever the scrollbar width). */}
      <div ref={header} className="sticky top-0 z-40 border-b border-line bg-white shadow-[0_1px_2px_rgb(0_0_0/0.03)]">
        <div className="grid" style={{ gridTemplateColumns: cols }}>
          <div className="flex items-end justify-end px-2 pb-1.5 text-[10px] text-slate-400" title="Times are in your computer's time zone">
            {zone}
          </div>
          {days.map((d) => {
            const today = sameDay(d, now);
            const weekend = d.getDay() === 0 || d.getDay() === 6;
            return (
              <div
                key={d.toISOString()}
                className={`relative min-w-0 border-l border-line px-3 pt-2.5 pb-2 ${today ? "bg-brand-50/70" : weekend ? "bg-slate-50" : ""}`}
                aria-current={today ? "date" : undefined}
              >
                {today && <span aria-hidden="true" className="absolute inset-x-0 top-0 h-[3px] bg-brand-600" />}
                <div className="flex min-w-0 items-baseline gap-2">
                  <span className={`text-[22px] leading-none tabular-nums ${today ? "font-semibold text-brand-700" : "font-light text-slate-800"}`}>
                    {d.getDate()}
                  </span>
                  <span className={`truncate text-[12.5px] ${today ? "font-semibold text-brand-700" : weekend ? "text-slate-400" : "text-slate-500"}`}>
                    {d.toLocaleDateString([], { weekday: days.length > 5 ? "short" : "long" })}
                  </span>
                </div>
                {today && <div className="mt-1 text-[10.5px] font-medium tracking-wide text-brand-700 uppercase">Today</div>}
              </div>
            );
          })}
        </div>

        {allDay.length > 0 && (
          <div className="grid border-t border-line" style={{ gridTemplateColumns: cols }}>
            <div className="px-2 py-1.5 text-right text-[11px] text-slate-500">All day</div>
            {days.map((d) => {
              const next = addDays(d, 1);
              const weekend = d.getDay() === 0 || d.getDay() === 6;
              const items = allDay.filter((e) => e.start < next && e.end > d);
              return (
                <div key={d.toISOString()} className={`min-w-0 space-y-1 border-l border-line p-1 ${weekend ? "bg-slate-50" : ""}`}>
                  {items.map((e) => {
                    const t = tone(e, selected === e.key, now);
                    return (
                      <button
                        key={e.key}
                        type="button"
                        onClick={() => onOpen(e)}
                        aria-label={aria(e, now)}
                        aria-pressed={selected === e.key}
                        title={aria(e, now)}
                        className={`flex w-full overflow-hidden rounded-md border border-l-0 text-left text-xs transition hover:brightness-[0.98] ${t.block}`}
                      >
                        <span aria-hidden="true" className={`w-[3px] shrink-0 ${t.bar}`} />
                        <span className={`truncate px-1.5 py-[3px] font-medium ${isCancelled(e) ? "line-through" : ""}`}>{entryTitle(e)}</span>
                      </button>
                    );
                  })}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {empty && (
        <div className="pointer-events-none sticky top-24 z-30 flex h-0 justify-center" role="status">
          <div className="mt-6 flex items-center gap-2 rounded-full border border-line bg-white/95 px-4 py-2 text-[13px] text-slate-600 shadow-sm">
            <IconToday className="h-4 w-4 text-slate-400" />
            {empty}
          </div>
        </div>
      )}

      {/* Hours */}
      <div className="relative grid" style={{ gridTemplateColumns: cols, height: 24 * HOUR_PX }}>
        <div className="relative" aria-hidden="true">
          {Array.from({ length: 24 }, (_, h) =>
            h === 0 || (showsToday && Math.abs(h * 60 - nowMinutes) < 14) ? null : (
              <div
                key={h}
                className="absolute right-2.5 -translate-y-1/2 text-[11px] whitespace-nowrap text-slate-500 tabular-nums"
                style={{ top: h * HOUR_PX }}
              >
                {hourLabel(h, h12)}
              </div>
            ),
          )}
          {showsToday && (
            <div
              className="absolute right-1 z-30 -translate-y-1/2 rounded bg-rose-600 px-1 py-px text-[10px] font-semibold whitespace-nowrap text-white tabular-nums"
              style={{ top: nowTop }}
            >
              {shortClock(now, h12)}
            </div>
          )}
        </div>

        {days.map((d) => {
          const dayStart = d.getTime();
          const dayEnd = addDays(d, 1).getTime();
          const weekend = d.getDay() === 0 || d.getDay() === 6;
          const isToday = sameDay(d, now);
          const shade = weekend ? "var(--color-slate-100)" : "var(--color-slate-50)";
          const band = weekend
            ? `linear-gradient(${shade}, ${shade})`
            : `linear-gradient(to bottom, ${shade} ${WORK_START * HOUR_PX}px, transparent ${WORK_START * HOUR_PX}px, transparent ${WORK_END * HOUR_PX}px, ${shade} ${WORK_END * HOUR_PX}px)`;
          // Clip each meeting to this day (overnight meetings show in both days).
          const pieces = timed
            .filter((e) => e.start.getTime() < dayEnd && e.end.getTime() > dayStart)
            .map((e) => ({
              e,
              start: new Date(Math.max(e.start.getTime(), dayStart)),
              end: new Date(Math.min(e.end.getTime(), dayEnd)),
            }));
          return (
            <div
              key={d.toISOString()}
              className="relative border-l border-line"
              style={{
                backgroundImage: [
                  "linear-gradient(to bottom, var(--color-line) 1px, transparent 1px)",
                  "linear-gradient(to bottom, rgb(20 26 36 / 0.035) 1px, transparent 1px)",
                  band,
                ].join(", "),
                backgroundSize: `100% ${HOUR_PX}px, 100% ${HOUR_PX / 2}px, 100% 100%`,
                backgroundPosition: `0 0, 0 ${HOUR_PX / 2}px, 0 0`,
              }}
            >
              {layoutDay(pieces).map(({ item, col, cols: n }) => (
                <Block
                  key={item.e.key}
                  e={item.e}
                  start={item.start}
                  end={item.end}
                  dayStart={dayStart}
                  col={col}
                  cols={n}
                  now={now}
                  selected={selected === item.e.key}
                  onOpen={onOpen}
                />
              ))}
              {isToday && (
                <div className="pointer-events-none absolute inset-x-0 z-30" style={{ top: nowTop }} aria-hidden="true">
                  <div className="absolute -top-[5px] -left-[6px] h-[11px] w-[11px] rounded-full bg-rose-600 ring-2 ring-white" />
                  <div className="h-[2px] -translate-y-1/2 bg-rose-600" />
                </div>
              )}
            </div>
          );
        })}

        {/* The current time, faintly across the other days of the week. */}
        {showsToday && (
          <div
            className="pointer-events-none absolute right-0 z-[5] border-t border-rose-400/50"
            style={{ top: nowTop, left: GUTTER }}
            aria-hidden="true"
          />
        )}
      </div>
    </div>
  );
}

/** One day as a list, for narrow screens. */
export function DayAgenda({
  day,
  entries,
  now,
  onOpen,
}: {
  day: Date;
  entries: Entry[];
  now: Date;
  onOpen: (e: Entry) => void;
}) {
  const start = day.getTime();
  const end = addDays(day, 1).getTime();
  const items = entries.filter((e) => e.start.getTime() < end && e.end.getTime() > start);
  if (items.length === 0) {
    return (
      <div className="flex flex-col items-center px-4 py-12 text-center">
        <span className="flex h-10 w-10 items-center justify-center rounded-full bg-slate-100 text-slate-400">
          <IconToday className="h-5 w-5" />
        </span>
        <p className="mt-3 text-sm font-medium text-slate-800">No meetings on this day</p>
        <p className="mt-1 text-[13px] text-slate-500">Your calendar is clear.</p>
      </div>
    );
  }
  return (
    <ul className="divide-y divide-line">
      {items.map((e) => {
        const loc = where(e);
        const by = sharedBy(e);
        const cancelled = isCancelled(e);
        const live = !e.allDay && e.start <= now && e.end > now;
        const t = tone(e, false, now);
        const tags = badges(e, now);
        return (
          <li key={e.key}>
            <button
              type="button"
              onClick={() => onOpen(e)}
              aria-label={aria(e, now)}
              className="flex w-full gap-3 px-4 py-3 text-left transition hover:bg-slate-50"
            >
              <span className="w-16 shrink-0 pt-px text-[13px] tabular-nums">
                {e.allDay ? (
                  <span className="text-slate-600">All day</span>
                ) : (
                  <>
                    <span className="block font-medium text-slate-800">{shortClock(e.start)}</span>
                    <span className="block text-xs text-slate-500">{shortClock(e.end)}</span>
                  </>
                )}
              </span>
              <span aria-hidden="true" className={`w-[3px] shrink-0 rounded-full ${t.bar}`} />
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2">
                  <span className={`truncate text-[14px] font-medium ${isDeclined(e) ? "text-slate-500" : "text-slate-900"} ${cancelled ? "line-through" : ""}`}>
                    {entryTitle(e)}
                  </span>
                  {live && (
                    <span className="shrink-0 rounded-full bg-rose-50 px-1.5 py-px text-[10.5px] font-semibold text-rose-700 ring-1 ring-rose-200 ring-inset">
                      Now
                    </span>
                  )}
                </span>
                {loc && <span className="block truncate text-xs text-slate-500">{loc}</span>}
                {by && <span className="block truncate text-xs text-slate-500">{by}</span>}
                {tags.length > 0 && (
                  <span className="mt-1.5 block">
                    <Badges items={tags} className="bg-slate-50 text-slate-600 ring-slate-200" />
                  </span>
                )}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

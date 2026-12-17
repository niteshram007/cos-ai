"use client";

import { useEffect, useRef } from "react";
import { entryTitle, isCancelled, layoutDay, type Entry } from "../_lib/entries";
import { addDays, fmtClock, sameDay, timeRange } from "../_lib/time";
import { whereLabel } from "./sections";

const HOUR_PX = 48;
const GUTTER = "3.5rem";

function where(e: Entry): string | null {
  return e.kind === "own" ? whereLabel(e.m) : null;
}

/** "Shared by Ravi Kumar" for meetings (or notes) a colleague shared. */
function sharedBy(e: Entry): string | null {
  if (e.kind === "shared") return `Shared by ${e.s.owner}`;
  return e.shares.length ? `Notes shared by ${e.shares.map((s) => s.owner).join(", ")}` : null;
}

function blockTone(e: Entry, selected: boolean): string {
  if (e.kind === "shared") {
    return selected
      ? "border-slate-500 bg-slate-200 text-slate-900"
      : "border-slate-400 bg-slate-100 text-slate-800 hover:bg-slate-200/70";
  }
  const tentative = ["tentative", "free"].includes((e.m.show_as ?? "").toLowerCase());
  if (selected) return "border-brand-700 bg-brand-100 text-slate-900";
  return tentative
    ? "border-brand-400 bg-white text-slate-800 hover:bg-brand-50 [background-image:repeating-linear-gradient(135deg,transparent_0_6px,rgb(124_92_255/0.06)_6px_12px)]"
    : "border-brand-500 bg-brand-50 text-slate-800 hover:bg-brand-100/70";
}

function aria(e: Entry): string {
  return [entryTitle(e), timeRange(e.start, e.end), where(e), sharedBy(e), isCancelled(e) ? "Cancelled" : null]
    .filter(Boolean)
    .join(", ");
}

/** Week / work week / day grid: hours as rows, days as columns, meetings as blocks. */
export function WeekGrid({
  days,
  entries,
  now,
  selected,
  onOpen,
}: {
  days: Date[];
  entries: Entry[];
  now: Date;
  selected: string | null;
  onOpen: (e: Entry) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const showsToday = days.some((d) => sameDay(d, now));
  const firstDay = days[0].getTime();

  // Open at the working day (or an hour before now on today's week), like Teams.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const hour = showsToday ? Math.max(0, now.getHours() - 1) : 8;
    el.scrollTop = hour * HOUR_PX;
    // Only when the range changes, not every minute as `now` ticks.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firstDay, days.length]);

  const allDay = entries.filter((e) => e.allDay);
  const timed = entries.filter((e) => !e.allDay);
  const cols = `${GUTTER} repeat(${days.length}, minmax(0, 1fr))`;

  return (
    <div
      ref={scroller}
      className="relative h-[calc(100dvh-12rem)] min-h-[440px] overflow-y-auto rounded-md border border-line bg-white"
    >
      {/* Day headers and all-day row stay on top while the hours scroll (same scroll box, so the
          columns line up with the grid below whatever the scrollbar width). */}
      <div className="sticky top-0 z-40 bg-white">
      <div className="grid border-b border-line" style={{ gridTemplateColumns: cols }}>
        <div />
        {days.map((d) => {
          const today = sameDay(d, now);
          const weekend = d.getDay() === 0 || d.getDay() === 6;
          return (
            <div
              key={d.toISOString()}
              className={`border-l border-line px-2 py-2 ${today ? "shadow-sm" : ""} ${weekend ? "bg-slate-50" : ""}`}
            >
              <div className={`text-[22px] leading-none font-light tabular-nums ${today ? "font-normal text-brand-700" : "text-slate-800"}`}>
                {d.getDate()}
              </div>
              <div className={`mt-1 text-xs ${today ? "font-medium text-brand-700" : "text-slate-500"}`}>
                {d.toLocaleDateString([], { weekday: "long" })}
              </div>
            </div>
          );
        })}
      </div>

      {/* All-day row */}
      {allDay.length > 0 && (
        <div className="grid border-b border-line" style={{ gridTemplateColumns: cols }}>
          <div className="px-1 py-1.5 text-right text-[10px] text-slate-400">All day</div>
          {days.map((d) => {
            const next = addDays(d, 1);
            const items = allDay.filter((e) => e.start < next && e.end > d);
            return (
              <div key={d.toISOString()} className="space-y-1 border-l border-line p-1">
                {items.map((e) => (
                  <button
                    key={e.key}
                    type="button"
                    onClick={() => onOpen(e)}
                    aria-label={aria(e)}
                    className={`block w-full truncate rounded border-l-[3px] px-1.5 py-0.5 text-left text-xs ${blockTone(e, selected === e.key)}`}
                  >
                    {entryTitle(e)}
                  </button>
                ))}
              </div>
            );
          })}
        </div>
      )}

      </div>

      {/* Hours */}
      <div className="pt-2">
        <div className="grid" style={{ gridTemplateColumns: cols, height: 24 * HOUR_PX }}>
          <div className="relative">
            {Array.from({ length: 24 }, (_, h) => (
              <div key={h} className="absolute right-2 -translate-y-1/2 text-[11px] text-slate-400 tabular-nums" style={{ top: h * HOUR_PX }}>
                {h === 0 ? "" : fmtClock(new Date(2000, 0, 1, h))}
              </div>
            ))}
          </div>
          {days.map((d) => {
            const dayStart = d.getTime();
            const dayEnd = addDays(d, 1).getTime();
            const weekend = d.getDay() === 0 || d.getDay() === 6;
            // Clip each meeting to this day (overnight meetings show in both days).
            const pieces = timed
              .filter((e) => e.start.getTime() < dayEnd && e.end.getTime() > dayStart)
              .map((e) => ({
                e,
                start: new Date(Math.max(e.start.getTime(), dayStart)),
                end: new Date(Math.min(e.end.getTime(), dayEnd)),
              }));
            const isToday = sameDay(d, now);
            const nowTop = ((now.getTime() - dayStart) / 3_600_000) * HOUR_PX;
            return (
              <div key={d.toISOString()} className={`relative border-l border-line ${weekend ? "bg-slate-50/70" : ""}`}>
                {Array.from({ length: 24 }, (_, h) => (
                  <div key={h} className="absolute inset-x-0 border-t border-line" style={{ top: h * HOUR_PX, height: HOUR_PX }}>
                    <div className="absolute inset-x-0 top-1/2 border-t border-dotted border-slate-100" />
                  </div>
                ))}
                {layoutDay(pieces).map(({ item, col, cols: n }) => {
                  const { e } = item;
                  const top = ((item.start.getTime() - dayStart) / 3_600_000) * HOUR_PX;
                  const height = Math.max(20, ((item.end.getTime() - item.start.getTime()) / 3_600_000) * HOUR_PX - 2);
                  const compact = height < 40;
                  const loc = where(e);
                  const by = sharedBy(e);
                  const cancelled = isCancelled(e);
                  return (
                    <button
                      key={e.key}
                      type="button"
                      onClick={() => onOpen(e)}
                      aria-label={aria(e)}
                      title={aria(e)}
                      className={`absolute overflow-hidden rounded-[4px] border-l-[3px] px-1.5 text-left text-xs leading-tight transition-colors focus-visible:z-20 ${blockTone(e, selected === e.key)} ${cancelled ? "opacity-60" : ""} ${compact ? "py-0.5" : "py-1"}`}
                      style={{
                        top: top + 1,
                        height,
                        left: `calc(${(col / n) * 100}% + 2px)`,
                        width: `calc(${100 / n}% - 4px)`,
                        zIndex: selected === e.key ? 15 : 10,
                      }}
                    >
                      {compact ? (
                        <span className="block truncate">
                          <span className={`font-medium ${cancelled ? "line-through" : ""}`}>{entryTitle(e)}</span>
                          <span className="text-slate-500">, {fmtClock(e.start)}</span>
                        </span>
                      ) : (
                        <>
                          <span className={`block truncate font-medium ${cancelled ? "line-through" : ""}`}>{entryTitle(e)}</span>
                          <span className="block truncate text-slate-600">{timeRange(e.start, e.end)}</span>
                          {loc && <span className="block truncate text-slate-500">{loc}</span>}
                          {by && <span className="block truncate text-slate-500">{by}</span>}
                          {cancelled && <span className="block truncate text-rose-700">Cancelled</span>}
                        </>
                      )}
                    </button>
                  );
                })}
                {isToday && (
                  <div className="pointer-events-none absolute inset-x-0 z-30" style={{ top: nowTop }} aria-hidden="true">
                    <div className="absolute -top-[4px] -left-[5px] h-[9px] w-[9px] rounded-full bg-rose-600" />
                    <div className="border-t-2 border-rose-600" />
                  </div>
                )}
              </div>
            );
          })}
        </div>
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
    return <p className="rounded-md border border-line bg-white px-4 py-6 text-center text-sm text-slate-500">No meetings on this day.</p>;
  }
  return (
    <ul className="divide-y divide-line overflow-hidden rounded-md border border-line bg-white">
      {items.map((e) => {
        const loc = where(e);
        const by = sharedBy(e);
        const cancelled = isCancelled(e);
        const live = e.start <= now && e.end > now;
        return (
          <li key={e.key}>
            <button
              type="button"
              onClick={() => onOpen(e)}
              className={`flex w-full gap-3 px-4 py-3 text-left hover:bg-slate-50 ${cancelled ? "opacity-60" : ""}`}
            >
              <span className="w-24 shrink-0 text-sm text-slate-500 tabular-nums">
                {e.allDay ? "All day" : (
                  <>
                    {fmtClock(e.start)}
                    <span className="block text-xs">{fmtClock(e.end)}</span>
                  </>
                )}
              </span>
              <span
                aria-hidden="true"
                className={`w-[3px] shrink-0 rounded-full ${e.kind === "shared" ? "bg-slate-400" : "bg-brand-500"}`}
              />
              <span className="min-w-0 flex-1">
                <span className={`block truncate font-medium text-slate-900 ${cancelled ? "line-through" : ""}`}>{entryTitle(e)}</span>
                {loc && <span className="block truncate text-xs text-slate-500">{loc}</span>}
                {by && <span className="block truncate text-xs text-slate-500">{by}</span>}
                {live && <span className="mt-0.5 block text-xs font-medium text-rose-700">Now</span>}
                {cancelled && <span className="mt-0.5 block text-xs text-rose-700">Cancelled</span>}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

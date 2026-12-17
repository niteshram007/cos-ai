"use client";

import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ErrorBox, btn, btnPrimary, input, localToday } from "@cos/ui";
import { api, errorText, type Commitment } from "@cos/api-client";
import { IconChevronLeft, IconCommitments, IconPlus, IconSearch } from "@/components/icons";
import { AddForm, Detail } from "./_components/Detail";
import { GroupedList, ListSkeleton } from "./_components/List";
import { groupItems, isOverdue, sortItems, type SortKey } from "./_lib/format";

/** The shared input style, sized to its content (selects). */
const inputAuto = input.replace("w-full", "w-auto");

/* Commitments: a list on the left, the selected commitment's details on the right. The selection
   is in the URL (?id=) so a commitment can be linked to. */

type StatusFilter = "open" | "done" | "all";
type DirectionFilter = "all" | Commitment["direction"];

const STATUS_TABS: { key: StatusFilter; label: string }[] = [
  { key: "open", label: "Open" },
  { key: "done", label: "Done" },
  { key: "all", label: "All" },
];

const DIRECTIONS: { key: DirectionFilter; label: string }[] = [
  { key: "all", label: "Both" },
  { key: "i_owe", label: "I owe" },
  { key: "owed_to_me", label: "Owed to me" },
];

function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  role = "group",
}: {
  label: string;
  value: T;
  options: { key: T; label: string }[];
  onChange: (v: T) => void;
  role?: "group" | "tablist";
}) {
  return (
    <div className="flex rounded-lg bg-slate-100 p-0.5 text-[13px]" role={role} aria-label={label}>
      {options.map((o) => (
        <button
          key={o.key}
          type="button"
          role={role === "tablist" ? "tab" : undefined}
          aria-selected={role === "tablist" ? value === o.key : undefined}
          aria-pressed={role === "group" ? value === o.key : undefined}
          onClick={() => onChange(o.key)}
          className={`rounded-md px-2.5 py-1 whitespace-nowrap transition ${value === o.key ? "bg-white font-medium text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

function Stat({ label, value, tone = "text-slate-900" }: { label: string; value: number; tone?: string }) {
  return (
    <div className="min-w-0 px-4 py-3">
      <div className={`text-xl leading-none font-semibold tabular-nums ${tone}`}>{value}</div>
      <div className="mt-1 truncate text-[12px] text-slate-500">{label}</div>
    </div>
  );
}

function CommitmentsView() {
  const router = useRouter();
  const params = useSearchParams();
  const selectedId = params.get("id");
  const today = localToday();

  const [status, setStatus] = useState<StatusFilter>("open");
  const [direction, setDirection] = useState<DirectionFilter>("all");
  const [sort, setSort] = useState<SortKey>("overdue");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Commitment[] | null>(null);
  const [extra, setExtra] = useState<Commitment | null>(null);
  const [missing, setMissing] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .commitments(status)
      .then((r) => {
        setItems([...(r.i_owe ?? []), ...(r.owed_to_me ?? [])]);
        setError(null);
      })
      .catch((e) => setError(errorText(e, "Could not load commitments.")));
  }, [status]);
  useEffect(load, [load]);

  const select = useCallback(
    (id: string | null) => {
      setAdding(false);
      router.replace(id ? `/app/commitments?id=${encodeURIComponent(id)}` : "/app/commitments", { scroll: false });
    },
    [router],
  );

  const fromList = items?.find((c) => c.id === selectedId) ?? null;
  const selected = fromList ?? (extra?.id === selectedId ? extra : null);

  // A linked commitment outside the current filter (or just changed status): fetch it on its own.
  const loadExtra = useCallback(() => {
    if (!selectedId) return;
    api
      .commitment(selectedId)
      .then((c) => {
        setExtra(c);
        setMissing(null);
      })
      .catch(() => setMissing(selectedId));
  }, [selectedId]);
  useEffect(() => {
    if (!items || !selectedId || fromList || extra?.id === selectedId || missing === selectedId) return;
    loadExtra();
  }, [items, selectedId, fromList, extra, missing, loadExtra]);

  const changed = () => {
    load();
    if (selectedId && !fromList) loadExtra();
    else if (selectedId) setExtra(null);
  };

  const visible = useMemo(() => {
    if (!items) return null;
    const q = query.trim().toLowerCase();
    const filtered = items.filter(
      (c) =>
        (direction === "all" || c.direction === direction) &&
        (!q ||
          c.description.toLowerCase().includes(q) ||
          (c.counterparty ?? "").toLowerCase().includes(q) ||
          (c.source?.subject ?? "").toLowerCase().includes(q) ||
          (c.meeting?.subject ?? "").toLowerCase().includes(q)),
    );
    return sortItems(filtered, sort, today);
  }, [items, direction, query, sort, today]);

  const overdue = items?.filter((c) => isOverdue(c, today)).length ?? 0;
  const filtering = direction !== "all" || query.trim() !== "";
  const showDetail = adding || !!selectedId;

  const emptyText =
    status === "open"
      ? "No open commitments. New ones are picked up from your email and meetings, or you can add one."
      : status === "done"
        ? "Nothing marked done yet."
        : "No commitments yet.";

  const open = items?.filter((c) => c.status === "open") ?? [];
  const groups = visible ? groupItems(visible, sort, today) : null;
  const clearFilters = () => {
    setDirection("all");
    setQuery("");
  };
  const startAdding = () => {
    setAdding(true);
    if (selectedId) router.replace("/app/commitments", { scroll: false });
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Commitments</h1>
          <p className="mt-1 max-w-xl text-sm text-slate-500">What you have promised others and what others have promised you, from email, meetings and your own entries.</p>
        </div>
        <button type="button" className={`${btnPrimary} inline-flex items-center gap-1.5`} onClick={startAdding}>
          <IconPlus className="h-4 w-4" />
          New commitment
        </button>
      </div>

      {error && <ErrorBox>{error}</ErrorBox>}

      {status !== "done" && items && items.length > 0 && (
        <div className="hidden grid-cols-4 divide-x divide-line overflow-hidden rounded-xl border border-line bg-white shadow-sm sm:grid">
          <Stat label="Open" value={open.length} />
          <Stat label="Overdue" value={overdue} tone={overdue > 0 ? "text-rose-700" : "text-slate-900"} />
          <Stat label="You owe" value={open.filter((c) => c.direction === "i_owe").length} tone="text-brand-700" />
          <Stat label="Owed to you" value={open.filter((c) => c.direction === "owed_to_me").length} tone="text-emerald-700" />
        </div>
      )}

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,440px)_minmax(0,1fr)]">
        <nav
          aria-label="Commitments"
          className={`min-w-0 overflow-hidden rounded-xl border border-line bg-white shadow-sm ${showDetail ? "hidden lg:block" : ""}`}
        >
          <div className="space-y-2.5 border-b border-line p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Segmented label="Status" role="tablist" value={status} options={STATUS_TABS} onChange={setStatus} />
              <Segmented label="Direction" value={direction} options={DIRECTIONS} onChange={setDirection} />
            </div>
            <div className="flex gap-2">
              <label className="relative min-w-0 flex-1">
                <span className="sr-only">Search commitments</span>
                <IconSearch className="pointer-events-none absolute top-1/2 left-2.5 h-4 w-4 -translate-y-1/2 text-slate-400" />
                <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by task, person or source" className={`${input} py-1.5 pl-8`} />
              </label>
              <select aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as SortKey)} className={`${inputAuto} py-1.5`}>
                <option value="overdue">Overdue first</option>
                <option value="due">Due date</option>
                <option value="counterparty">Person</option>
              </select>
            </div>
          </div>

          {visible === null || groups === null ? (
            error ? null : <ListSkeleton />
          ) : visible.length === 0 ? (
            <div className="flex flex-col items-center px-6 py-12 text-center">
              <span className="flex h-10 w-10 items-center justify-center rounded-full bg-slate-100 text-slate-400">
                {filtering ? <IconSearch className="h-5 w-5" /> : <IconCommitments className="h-5 w-5" />}
              </span>
              <p className="mt-3 text-sm font-medium text-slate-800">{filtering ? "Nothing matches these filters" : status === "open" ? "You're all caught up" : "Nothing here yet"}</p>
              <p className="mt-1 max-w-xs text-[13px] text-slate-500">{filtering ? "Try another search or show both directions." : emptyText}</p>
              {filtering ? (
                <button type="button" className={`${btn} mt-4`} onClick={clearFilters}>
                  Clear filters
                </button>
              ) : (
                status === "open" && (
                  <button type="button" className={`${btn} mt-4 inline-flex items-center gap-1.5`} onClick={startAdding}>
                    <IconPlus className="h-4 w-4 text-slate-500" />
                    New commitment
                  </button>
                )
              )}
            </div>
          ) : (
            <>
              <p className="border-b border-line px-4 py-2 text-[12px] text-slate-500" aria-live="polite">
                {visible.length} commitment{visible.length === 1 ? "" : "s"}
                {overdue > 0 && <span className="text-rose-700"> · {overdue} overdue</span>}
              </p>
              <GroupedList groups={groups} selectedId={selectedId} today={today} onSelect={select} />
            </>
          )}
        </nav>

        <section aria-label="Commitment details" className={`min-w-0 lg:sticky lg:top-4 ${showDetail ? "" : "hidden lg:block"}`}>
          {adding ? (
            <AddForm
              onCancel={() => setAdding(false)}
              onAdded={(id) => {
                load();
                select(id);
              }}
            />
          ) : selected ? (
            <Detail key={selected.id} c={selected} today={today} onChanged={changed} onBack={() => select(null)} />
          ) : selectedId && missing === selectedId ? (
            <div className="rounded-xl border border-line bg-white p-6 text-sm text-slate-600 shadow-sm">
              <button type="button" onClick={() => select(null)} className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900 lg:hidden">
                <IconChevronLeft className="h-4 w-4" /> All commitments
              </button>
              <p className="font-medium text-slate-800">This commitment could not be found</p>
              <p className="mt-1">It may have been removed.</p>
            </div>
          ) : selectedId ? (
            <div className="rounded-xl border border-line bg-white p-6 shadow-sm" aria-busy="true">
              <div className="animate-pulse space-y-3">
                <span className="block h-4 w-24 rounded bg-slate-100" />
                <span className="block h-5 w-3/4 rounded bg-slate-100" />
                <span className="block h-4 w-1/2 rounded bg-slate-100" />
              </div>
              <p className="sr-only">Loading…</p>
            </div>
          ) : (
            <div className="flex flex-col items-center rounded-xl border border-dashed border-line-strong bg-white/60 px-6 py-16 text-center">
              <span className="flex h-11 w-11 items-center justify-center rounded-full bg-brand-50 text-brand-600">
                <IconCommitments className="h-5 w-5" />
              </span>
              <p className="mt-3 font-medium text-slate-800">Select a commitment</p>
              <p className="mt-1 max-w-xs text-sm text-slate-500">Its details, source and actions appear here.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

export default function CommitmentsPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-500">Loading…</p>}>
      <CommitmentsView />
    </Suspense>
  );
}

"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api, ApiError, errorText, type Report, type ReportKind, type ReportStats } from "@cos/api-client";
import { ErrorBox, Markdown, btn, btnPrimary } from "@cos/ui";
import { useWorkspace } from "@/components/Workspace";
import { IconChevronLeft, IconRefresh, IconReport } from "@/components/icons";

const KIND_LABEL: Record<ReportKind, string> = {
  morning: "Morning · 9 AM",
  afternoon: "Afternoon · 4 PM",
  manual: "On demand",
  weekly: "Weekly meetings digest",
};
const KIND_DOT: Record<ReportKind, string> = {
  morning: "bg-amber-400",
  afternoon: "bg-brand-500",
  manual: "bg-slate-400",
  weekly: "bg-emerald-500",
};

const STATS: { key: keyof ReportStats; label: (n: number) => string }[] = [
  { key: "completed_tasks", label: (n) => `${n} task${n === 1 ? "" : "s"} completed` },
  { key: "pending_tasks", label: (n) => `${n} task${n === 1 ? "" : "s"} pending` },
  { key: "approvals_pending", label: (n) => `${n} approval${n === 1 ? "" : "s"} waiting` },
  { key: "conversations", label: (n) => `${n} conversation${n === 1 ? "" : "s"}` },
  { key: "documents_created", label: (n) => `${n} document${n === 1 ? "" : "s"} created` },
  { key: "memories_added", label: (n) => `${n} new memor${n === 1 ? "y" : "ies"}` },
];

const WEEKLY_STATS: { key: keyof ReportStats; label: (n: number) => string }[] = [
  { key: "meetings", label: (n) => `${n} meeting${n === 1 ? "" : "s"}` },
  { key: "decisions", label: (n) => `${n} decision${n === 1 ? "" : "s"}` },
  { key: "open_actions", label: (n) => `${n} open action${n === 1 ? "" : "s"}` },
  { key: "overdue", label: (n) => `${n} overdue` },
];

const fmtDay = (iso: string) => new Date(iso).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
const fmtTime = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const fmtPeriod = (r: Report) => {
  const a = new Date(r.period_start);
  const b = new Date(r.period_end);
  const sameDay = a.toDateString() === b.toDateString();
  return sameDay ? `${fmtDay(r.period_start)}, ${fmtTime(r.period_start)} – ${fmtTime(r.period_end)}` : `${fmtDay(r.period_start)} ${fmtTime(r.period_start)} – ${fmtDay(r.period_end)} ${fmtTime(r.period_end)}`;
};

function StatChips({ stats }: { stats: ReportStats }) {
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label="Report statistics">
      {(stats.meetings !== undefined ? WEEKLY_STATS : STATS).filter((s) => s.key !== "memories_added" || stats.memories_added > 0).map((s) => {
        const n = stats[s.key] ?? 0;
        const warn = (s.key === "approvals_pending" || s.key === "overdue") && n > 0;
        return (
          <li
            key={s.key}
            className={`rounded-full border px-2.5 py-1 text-[12.5px] ${warn ? "border-amber-200 bg-amber-50 text-amber-800" : "border-line bg-white text-slate-600"}`}
          >
            {s.label(n)}
          </li>
        );
      })}
    </ul>
  );
}

function ReportsView() {
  const router = useRouter();
  const params = useSearchParams();
  const paramId = params.get("id");
  const { reportsVersion } = useWorkspace();
  const [reports, setReports] = useState<Report[] | null>(null);
  const [extra, setExtra] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .reports(30)
      .then((r) => setReports(r.reports))
      .catch((err) => setError(errorText(err, "Could not load reports.")));
  }, []);
  useEffect(() => {
    load();
  }, [load, reportsVersion]);

  const selectedId = paramId ?? reports?.[0]?.id ?? null;
  const fromList = reports?.find((r) => r.id === selectedId) ?? null;
  const selected = fromList ?? (extra?.id === selectedId ? extra : null);

  // A report that isn't in the recent list (an old link): fetch it on its own.
  useEffect(() => {
    if (!reports || !selectedId || fromList || extra?.id === selectedId) return;
    api
      .report(selectedId)
      .then(setExtra)
      .catch(() => setError("That report couldn't be found."));
  }, [reports, selectedId, fromList, extra]);

  const select = (id: string | null) => router.replace(id ? `/app/reports?id=${encodeURIComponent(id)}` : "/app/reports", { scroll: false });

  const weekly = async () => {
    setGenerating(true);
    setNotice(null);
    setError(null);
    try {
      const r = await api.generateWeekly();
      setReports((all) => [r, ...(all ?? []).filter((x) => x.id !== r.id && !(x.kind === "weekly" && x.title === r.title))]);
      select(r.id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) setNotice("Please wait a few minutes before making another digest.");
      else setError(errorText(err, "Could not make the weekly digest."));
    } finally {
      setGenerating(false);
    }
  };

  const generate = async () => {
    setGenerating(true);
    setNotice(null);
    setError(null);
    try {
      const r = await api.generateReport();
      setReports((all) => [r, ...(all ?? []).filter((x) => x.id !== r.id)]);
      select(r.id);
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) setNotice("Please wait a few minutes before generating another report.");
      else setError(errorText(err, "Could not generate a report."));
    } finally {
      setGenerating(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Reports</h1>
          <p className="mt-1 max-w-xl text-sm text-slate-500">What COS AI got done, what’s still open and what needs you. A report arrives every morning at 9 AM and afternoon at 4 PM.</p>
        </div>
        <span className="flex gap-2">
        <button onClick={weekly} disabled={generating} className={btn} title="Decisions, risks and next week, from this week's meetings. Also arrives every Friday at 5 PM.">
          Weekly meetings digest
        </button>
        <button onClick={generate} disabled={generating} className={`${btnPrimary} inline-flex items-center gap-2`}>
          {generating ? <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white/40 border-t-white" aria-hidden="true" /> : <IconRefresh className="h-4 w-4" />}
          {generating ? "Generating…" : "Generate now"}
        </button>
        </span>
      </div>

      {notice && (
        <div role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {notice}
        </div>
      )}
      {error && <ErrorBox>{error}</ErrorBox>}

      {!reports && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {reports && reports.length === 0 && !selected && (
        <div className="rounded-2xl border border-dashed border-line-strong bg-white/60 p-10 text-center">
          <IconReport className="mx-auto h-6 w-6 text-slate-400" />
          <p className="mt-3 font-medium text-slate-800">No reports yet</p>
          <p className="mt-1 text-sm text-slate-500">The first one arrives at the next 9 AM or 4 PM, or generate one now.</p>
        </div>
      )}

      {reports && (reports.length > 0 || selected) && (
        <div className="grid gap-6 lg:grid-cols-[300px_minmax(0,1fr)]">
          <nav aria-label="Reports" className={paramId ? "hidden lg:block" : ""}>
            <ul className="space-y-1">
              {reports.map((r) => {
                const active = r.id === selectedId;
                return (
                  <li key={r.id}>
                    <button
                      onClick={() => select(r.id)}
                      aria-current={active ? "true" : undefined}
                      className={`w-full rounded-xl border px-3.5 py-2.5 text-left transition ${active ? "border-line-strong bg-white shadow-[0_1px_2px_rgb(0_0_0/0.04)]" : "border-transparent hover:bg-black/[0.035]"}`}
                    >
                      <div className="truncate text-[14px] font-medium text-slate-900">{r.title}</div>
                      <div className="mt-0.5 flex items-center gap-1.5 text-[12px] text-slate-500">
                        <span className={`h-1.5 w-1.5 rounded-full ${KIND_DOT[r.kind]}`} aria-hidden="true" />
                        {KIND_LABEL[r.kind]} · {fmtDay(r.created_at)}
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          </nav>

          <article className={`min-w-0 ${paramId ? "" : "hidden lg:block"}`}>
            {paramId && (
              <button onClick={() => select(null)} className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900 lg:hidden">
                <IconChevronLeft className="h-4 w-4" /> All reports
              </button>
            )}
            {selected ? (
              <div className="animate-fade-in rounded-2xl border border-line bg-white p-5 shadow-[0_1px_2px_rgb(0_0_0/0.03)] sm:p-7">
                <div className="text-[12.5px] text-slate-500">
                  {KIND_LABEL[selected.kind]} · {fmtPeriod(selected)}
                </div>
                <h2 className="mt-1 text-xl font-semibold tracking-tight text-slate-900">{selected.title}</h2>
                <div className="mt-4">
                  <StatChips stats={selected.stats} />
                </div>
                <div className="mt-5 border-t border-line pt-2">
                  <Markdown text={selected.markdown} citations={{}} />
                </div>
                <p className="mt-6 text-[12px] text-slate-400">
                  Generated {fmtDay(selected.created_at)} at {fmtTime(selected.created_at)}
                  {selected.model ? ` · ${selected.model}` : ""}
                </p>
              </div>
            ) : (
              <p className="text-sm text-slate-500">Loading…</p>
            )}
          </article>
        </div>
      )}
    </div>
  );
}

export default function ReportsPage() {
  return (
    <Suspense fallback={<p className="text-sm text-slate-500">Loading…</p>}>
      <ReportsView />
    </Suspense>
  );
}

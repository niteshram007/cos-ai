"use client";

export const btn =
  "rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-900";
export const btnPrimary =
  "rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50";
export const input =
  "w-full rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm focus:border-brand-600 focus:outline-none dark:border-slate-700 dark:bg-slate-950";

type Tone = "neutral" | "good" | "warn" | "bad" | "info";
const TONES: Record<Tone, string> = {
  neutral: "bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
  good: "bg-emerald-100 text-emerald-800",
  warn: "bg-amber-100 text-amber-800",
  bad: "bg-rose-100 text-rose-800",
  info: "bg-brand-50 text-brand-700",
};

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: React.ReactNode }) {
  return <span className={`rounded px-2 py-0.5 text-xs whitespace-nowrap ${TONES[tone]}`}>{children}</span>;
}

export function ErrorBox({ children }: { children: React.ReactNode }) {
  return (
    <div role="alert" className="rounded-md bg-rose-50 p-3 text-sm break-words text-rose-800">
      {children}
    </div>
  );
}

/** Local calendar date string (YYYY-MM-DD) for "today" comparisons with API due dates. */
export function localToday(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function dueTone(due: string | null, today: string): Tone {
  if (!due) return "neutral";
  if (due < today) return "bad";
  const days = (Date.parse(due) - Date.parse(today)) / 86_400_000;
  return days <= 2 ? "warn" : "neutral";
}

export const RISK_LABELS: Record<string, string> = {
  payment_or_bank_change: "Payment / bank change",
  credential_request: "Credential request",
  unusual_urgency: "Unusual urgency",
  unknown_external_sender: "Unknown external sender",
  legal_or_compliance: "Legal / compliance",
  confidential_data: "Confidential data",
};

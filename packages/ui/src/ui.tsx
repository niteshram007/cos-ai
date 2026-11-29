"use client";

export const btn =
  "rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-700 shadow-[0_1px_0_rgb(0_0_0/0.03)] transition hover:border-slate-300 hover:bg-slate-50 disabled:opacity-40";
export const btnPrimary =
  "rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white transition hover:bg-slate-700 disabled:opacity-40";
export const input =
  "w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800 placeholder:text-slate-400 transition focus:border-brand-400 focus:outline-none focus:ring-3 focus:ring-brand-500/15";

type Tone = "neutral" | "good" | "warn" | "bad" | "info";
const TONES: Record<Tone, string> = {
  neutral: "border-slate-200 bg-slate-50 text-slate-600",
  good: "border-emerald-200 bg-emerald-50 text-emerald-700",
  warn: "border-amber-200 bg-amber-50 text-amber-800",
  bad: "border-rose-200 bg-rose-50 text-rose-700",
  info: "border-brand-200 bg-brand-50 text-brand-700",
};

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: React.ReactNode }) {
  return (
    <span className={`rounded-full border px-2 py-0.5 text-[11px] font-medium whitespace-nowrap ${TONES[tone]}`}>
      {children}
    </span>
  );
}

export function ErrorBox({ children }: { children: React.ReactNode }) {
  return (
    <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm break-words text-rose-800">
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

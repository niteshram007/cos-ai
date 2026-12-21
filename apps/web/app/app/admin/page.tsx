"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, errorText, type AdminOverview, type GraphPermissions } from "@cos/api-client";
import { Badge, Card, ErrorBox, btn, fmtAgo } from "@cos/ui";
import { useMe } from "@/components/Authed";
import { ACTION_LABELS, DailyBars, KIND_LABELS, LimitBar, RequestDecision, monthLabel, usd } from "@/components/admin/console";

const TEAMS: Record<string, [string, "good" | "warn" | "bad" | "neutral"]> = {
  ok: ["Working", "good"],
  permission_missing: ["Needs Presence.Read.All in Entra", "warn"],
  unavailable: ["Not reachable", "bad"],
  no_microsoft_account: ["No Microsoft account signed in", "neutral"],
};

/** Microsoft 365 permissions granted to the app, read from its tokens (2026-12-21). */
function Permissions() {
  const [data, setData] = useState<GraphPermissions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async (refresh: boolean) => {
    setBusy(true);
    try {
      setData(await api.adminGraphPermissions(refresh));
      setError(null);
    } catch (err) {
      setError(errorText(err, "Couldn't read the permissions."));
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => {
    api
      .adminGraphPermissions()
      .then(setData)
      .catch((err) => setError(errorText(err, "Couldn't read the permissions.")));
  }, []);
  const rows = data?.catalog ?? [];
  const extra = data ? data.delegated.filter((p) => !rows.some((r) => r.kind === "delegated" && r.permission === p)) : [];
  return (
    <Card
      title="Microsoft 365 permissions"
      action={
        <button onClick={() => load(true)} disabled={busy} className={`${btn} px-2 py-0.5 text-xs`}>
          {busy ? "Checking…" : "Check again"}
        </button>
      }
    >
      <p className="mb-3 text-[13px] text-slate-600">
        Read from the app&rsquo;s Microsoft tokens. A permission granted with admin consent in Microsoft Entra appears here within 15 minutes, and the feature
        that uses it switches on by itself.
      </p>
      {error && <ErrorBox>{error}</ErrorBox>}
      {data && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-line text-left text-[12px] text-slate-500">
                <th className="py-1.5 pr-3 font-medium">Permission</th>
                <th className="py-1.5 pr-3 font-medium">Type</th>
                <th className="py-1.5 pr-3 font-medium">Enables</th>
                <th className="py-1.5 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((r) => (
                <tr key={`${r.kind}:${r.permission}`}>
                  <td className="py-1.5 pr-3 font-mono text-[12.5px]">{r.permission}</td>
                  <td className="py-1.5 pr-3 text-slate-600">{r.kind === "delegated" ? "Delegated" : "Application"}</td>
                  <td className="py-1.5 pr-3 text-slate-700">{r.enables}</td>
                  <td className="py-1.5 whitespace-nowrap">
                    {r.granted ? (
                      <Badge tone="good">{r.in_use ? "Granted, in use" : "Granted"}</Badge>
                    ) : (
                      <Badge tone={r.in_use ? "warn" : "neutral"}>Not granted</Badge>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {extra.length > 0 && <p className="mt-3 text-[12.5px] text-slate-500">Also granted: {extra.join(", ")}</p>}
          <p className="mt-1 text-[12.5px] text-slate-500">
            Application permissions: {data.application.length ? data.application.join(", ") : "none granted"}
          </p>
        </div>
      )}
    </Card>
  );
}

function Stat({ label, value, hint }: { label: string; value: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div className="bg-white px-4 py-3">
      <dt className="text-[12px] text-slate-500">{label}</dt>
      <dd className="mt-0.5 text-lg font-semibold tabular-nums">{value}</dd>
      {hint && <dd className="text-[12px] text-slate-500">{hint}</dd>}
    </div>
  );
}

export default function OverviewPage() {
  const me = useMe();
  const [data, setData] = useState<AdminOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [check, setCheck] = useState<{ ok: boolean; message: string } | null>(null);
  const [checking, setChecking] = useState(false);

  const load = useCallback(() => {
    api
      .adminOverview()
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load the overview.")));
  }, []);
  useEffect(load, [load]);

  if (me.role !== "admin") return <ErrorBox>Only administrators can open this page.</ErrorBox>;

  const s = data?.spend;
  const change = s && s.last_month_to_date_usd > 0 ? (100 * (s.this_month.cost_usd - s.last_month_to_date_usd)) / s.last_month_to_date_usd : null;
  const teams = data ? (TEAMS[data.health.teams_call_detection] ?? [data.health.teams_call_detection, "neutral"]) : null;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Overview</h1>
        <p className="mt-1 text-sm text-slate-600">
          People, AI spend and limits, and what needs your attention. Figures are this month (UTC).
        </p>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      {!data && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {data && s && (
        <>
          <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line lg:grid-cols-4">
            <Stat
              label="People"
              value={data.people.active}
              hint={`${data.people.invited} invited · ${data.people.suspended} suspended`}
            />
            <Stat label="Signed in this week" value={data.people.signed_in_7d} />
            <Stat
              label={`AI spend, ${monthLabel(s.month)}`}
              value={usd.format(s.this_month.cost_usd)}
              hint={
                change === null
                  ? `Last month ${usd.format(s.last_month_usd)}`
                  : `${change >= 0 ? "+" : ""}${change.toFixed(0)}% on last month to date`
              }
            />
            <Stat
              label="Organisation budget"
              value={s.budget_usd > 0 ? `${s.budget_percent ?? 0}%` : "Not set"}
              hint={
                s.budget_usd > 0 ? (
                  `${usd.format(s.this_month.org_key_cost_usd)} of ${usd.format(s.budget_usd)}`
                ) : (
                  <Link href="/app/admin/settings" className="underline-offset-2 hover:underline">
                    Set one in Settings
                  </Link>
                )
              }
            />
          </dl>

          {(data.pending.allowance_requests.length > 0 || data.pending.model_requests > 0 || data.people.admins_without_2step > 0) && (
            <Card title="Needs your attention">
              <div className="grid gap-3">
                {data.pending.allowance_requests.map((r) => (
                  <RequestDecision
                    key={r.id}
                    request={r}
                    who={r.name ?? r.email}
                    onDone={(m) => {
                      setNotice(m);
                      load();
                    }}
                  />
                ))}
                {data.pending.model_requests > 0 && (
                  <p className="text-sm">
                    {data.pending.model_requests} AI model request{data.pending.model_requests === 1 ? "" : "s"} waiting ·{" "}
                    <Link href="/app/admin/people" className="font-medium underline-offset-2 hover:underline">
                      Review in People
                    </Link>
                  </p>
                )}
                {data.people.admins_without_2step > 0 && (
                  <p className="text-sm">
                    {data.people.admins_without_2step} administrator{data.people.admins_without_2step === 1 ? " has" : "s have"} no
                    two-step verification ·{" "}
                    <Link href="/app/admin/security" className="font-medium underline-offset-2 hover:underline">
                      See Security
                    </Link>
                  </p>
                )}
              </div>
            </Card>
          )}

          <div className="grid gap-6 lg:grid-cols-[3fr_2fr]">
            <Card
              title="AI spend this month"
              action={
                <Link href="/app/admin/usage" className="text-sm text-slate-600 hover:text-slate-900">
                  Usage →
                </Link>
              }
            >
              <DailyBars month={s.month} daily={s.this_month.daily} />
              <dl className="mt-4 grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
                {(Object.keys(KIND_LABELS) as (keyof typeof KIND_LABELS)[]).map((k) => (
                  <div key={k}>
                    <dt className="text-[12px] text-slate-500">{KIND_LABELS[k]}</dt>
                    <dd className="tabular-nums">{usd.format(s.this_month.parts[k] ?? 0)}</dd>
                  </div>
                ))}
              </dl>
            </Card>
            <Card title="Top spenders">
              {data.top_spenders.length === 0 && <p className="text-sm text-slate-500">No AI spend yet this month.</p>}
              <ol className="space-y-2 text-sm">
                {data.top_spenders.map((p) => (
                  <li key={p.grant_id} className="flex justify-between gap-2">
                    <span className="truncate">{p.name ?? p.email}</span>
                    <span className="tabular-nums">{usd.format(p.cost_usd)}</span>
                  </li>
                ))}
              </ol>
            </Card>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <Card title={`Near or at their limit${data.limits.reached ? ` (${data.limits.reached} at it)` : ""}`}>
              {data.limits.near.length === 0 && (
                <p className="text-sm text-slate-500">
                  Nobody is above 80% of their limit. The organisation&apos;s limit is{" "}
                  {data.limits.default_usd > 0 ? `${usd.format(data.limits.default_usd)} a month` : "off"}.
                </p>
              )}
              <ul className="space-y-3">
                {data.limits.near.map((p) => (
                  <li key={p.grant_id} className="text-sm">
                    <div className="mb-1 flex justify-between gap-2">
                      <span className="truncate font-medium">{p.name ?? p.email}</span>
                      {p.request && <Badge tone="warn">asks for more</Badge>}
                    </div>
                    <LimitBar spent={p.spent_usd} cap={p.cap_usd} />
                  </li>
                ))}
              </ul>
              {data.limits.near.length > 0 && (
                <Link href="/app/admin/people" className="mt-3 inline-block text-sm text-slate-600 hover:text-slate-900">
                  Change limits in People →
                </Link>
              )}
            </Card>
            <Card title="Health">
              <dl className="grid gap-2 text-sm">
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-600">Recordings waiting to transcribe</dt>
                  <dd className="tabular-nums">
                    {data.health.transcribe_queue ?? "unknown"} queued · {data.health.recordings_working} in progress
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-600">Recordings failed this week</dt>
                  <dd className="tabular-nums">
                    {data.health.recordings_failed_7d > 0 ? (
                      <Link href="/app/admin/recordings" className="font-medium text-rose-700 hover:underline">
                        {data.health.recordings_failed_7d}
                      </Link>
                    ) : (
                      0
                    )}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-600">Accurate transcripts in progress</dt>
                  <dd className="tabular-nums">{data.health.accurate_passes_waiting}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-slate-600">Teams call detection</dt>
                  <dd>{teams && <Badge tone={teams[1]}>{teams[0]}</Badge>}</dd>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <dt className="text-slate-600">Organisation Claude key</dt>
                  <dd className="flex items-center gap-2">
                    {check ? (
                      <Badge tone={check.ok ? "good" : "bad"}>{check.message}</Badge>
                    ) : (
                      <Badge tone={data.health.anthropic_configured ? "neutral" : "bad"}>
                        {data.health.anthropic_configured ? "Set" : "Not set"}
                      </Badge>
                    )}
                    <button
                      disabled={checking}
                      onClick={async () => {
                        setChecking(true);
                        try {
                          setCheck(await api.adminCheckAnthropic());
                        } catch (err) {
                          setCheck({ ok: false, message: errorText(err, "Check failed.") });
                        } finally {
                          setChecking(false);
                        }
                      }}
                      className={`${btn} px-2 py-0.5 text-xs`}
                    >
                      {checking ? "Checking…" : "Check"}
                    </button>
                  </dd>
                </div>
              </dl>
            </Card>
          </div>

          <Permissions />

          <Card
            title="Recent admin activity"
            action={
              <Link href="/app/admin/activity" className="text-sm text-slate-600 hover:text-slate-900">
                All activity →
              </Link>
            }
          >
            {data.recent_activity.length === 0 && <p className="text-sm text-slate-500">Nothing yet.</p>}
            <ul className="divide-y divide-line text-sm">
              {data.recent_activity.map((e) => (
                <li key={e.id} className="flex gap-3 py-2">
                  <span className="w-24 shrink-0 text-xs text-slate-500">{fmtAgo(e.ts)}</span>
                  <span className="min-w-0 break-words">
                    <span className="font-medium">{e.user ?? "system"}</span> {ACTION_LABELS[e.action] ?? e.action}
                    {e.target && <span className="text-slate-600"> · {e.target}</span>}
                  </span>
                </li>
              ))}
            </ul>
          </Card>
        </>
      )}
    </div>
  );
}

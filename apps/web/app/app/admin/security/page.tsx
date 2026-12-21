"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorText, type AdminSecurityRow } from "@cos/api-client";
import { Badge, ErrorBox, btn, fmtAgo } from "@cos/ui";
import { useMe } from "@/components/Authed";
import { PersonDialog } from "@/components/admin/console";

export default function SecurityPage() {
  const me = useMe();
  const [people, setPeople] = useState<AdminSecurityRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [open, setOpen] = useState<AdminSecurityRow | null>(null);
  const [now] = useState(() => Date.now());

  const load = useCallback(() => {
    api
      .adminSecurity()
      .then((r) => {
        setPeople(r.people);
        setError(null);
      })
      .catch((err) => setError(errorText(err, "Could not load security.")));
  }, []);
  useEffect(load, [load]);

  const signOut = async (p: AdminSecurityRow) => {
    if (!window.confirm(`Sign ${p.email} out everywhere? Their paired devices stay paired.`)) return;
    setBusy(p.grant_id);
    try {
      const r = await api.adminSignOutEverywhere(p.grant_id);
      setNotice(`${p.email}: ${r.sessions} session(s) signed out.`);
      load();
    } catch (err) {
      setError(errorText(err, "Could not sign them out."));
    } finally {
      setBusy(null);
    }
  };

  const adminsWithout = (people ?? []).filter((p) => p.role === "admin" && p.status === "active" && !p.mfa_enabled);
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Security</h1>
        <p className="mt-1 text-sm text-slate-600">
          How each person signs in, their open sessions and paired devices. Reset passwords and two-step verification in
          People.
        </p>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      {adminsWithout.length > 0 && (
        <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          {adminsWithout.map((p) => p.email).join(", ")} {adminsWithout.length === 1 ? "is an administrator" : "are administrators"}{" "}
          without two-step verification, so they can&apos;t open this console until they set it up.
        </div>
      )}
      <div className="overflow-x-auto rounded-lg border border-line bg-white">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-line bg-slate-50 text-[12px] text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Person</th>
              <th className="px-4 py-2 font-medium">Signs in with</th>
              <th className="px-4 py-2 font-medium">Two-step</th>
              <th className="px-4 py-2 font-medium">Last sign-in</th>
              <th className="px-4 py-2 text-right font-medium">Sessions</th>
              <th className="px-4 py-2 text-right font-medium">Devices</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {!people && !error && (
              <tr>
                <td colSpan={7} className="px-4 py-6 text-slate-500">
                  Loading…
                </td>
              </tr>
            )}
            {people?.map((p) => (
              <tr key={p.grant_id} className={p.status === "suspended" ? "text-slate-400" : ""}>
                <td className="px-4 py-2.5">
                  <div className="flex items-center gap-2 font-medium">
                    {p.name ?? p.email}
                    {p.role === "admin" && <Badge tone="warn">admin</Badge>}
                    {p.status !== "active" && <Badge tone={p.status === "suspended" ? "bad" : "info"}>{p.status}</Badge>}
                  </div>
                  {p.name && <div className="text-[12px] text-slate-500">{p.email}</div>}
                </td>
                <td className="px-4 py-2.5 text-xs">
                  {[p.microsoft && "Microsoft", p.has_password && "Password"].filter(Boolean).join(" · ") || "Not yet"}
                </td>
                <td className="px-4 py-2.5">{p.mfa_enabled ? <Badge tone="good">on</Badge> : <span className="text-xs">off</span>}</td>
                <td className="px-4 py-2.5 text-xs">{fmtAgo(p.last_login_at, now)}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{p.sessions}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{p.devices}</td>
                <td className="px-4 py-2.5 text-right whitespace-nowrap">
                  {p.principal_id && (
                    <button onClick={() => setOpen(p)} className={`${btn} px-2 py-0.5 text-xs`}>
                      Devices
                    </button>
                  )}{" "}
                  {p.sessions > 0 && p.principal_id !== me.id && (
                    <button
                      disabled={busy === p.grant_id}
                      onClick={() => void signOut(p)}
                      className={`${btn} px-2 py-0.5 text-xs text-rose-700`}
                    >
                      Sign out
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {open && (
        <PersonDialog
          grantId={open.grant_id}
          who={open.name ?? open.email}
          email={open.email}
          isMe={open.principal_id === me.id}
          start="devices"
          onClose={() => {
            setOpen(null);
            load();
          }}
          onChanged={load}
        />
      )}
    </div>
  );
}

"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorText, type AdminApiToken } from "@cos/api-client";
import { ErrorBox, fmtAgo } from "@cos/ui";
import { IntegrationsCard } from "@/components/IntegrationsCard";

function AllTokens() {
  const [tokens, setTokens] = useState<AdminApiToken[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [now] = useState(() => Date.now());
  const load = useCallback(() => {
    api
      .adminApiTokens()
      .then((d) => setTokens(d.tokens))
      .catch((e) => setError(errorText(e, "Could not load API tokens.")));
  }, []);
  useEffect(load, [load]);

  const revoke = async (t: AdminApiToken) => {
    if (!window.confirm(`Revoke "${t.name}" (${t.owner_email})? Anything using it stops working at once.`)) return;
    setBusy(t.id);
    setError(null);
    try {
      await api.adminRevokeApiToken(t.id);
      load();
    } catch (e) {
      setError(errorText(e, "Could not revoke the token."));
    } finally {
      setBusy(null);
    }
  };

  const status = (t: AdminApiToken) =>
    t.revoked_at ? "Revoked" : t.expires_at && Date.parse(t.expires_at) <= now ? "Expired" : "Active";
  return (
    <section className="space-y-3">
      <h2 className="text-lg font-semibold">All API tokens</h2>
      {error && <ErrorBox>{error}</ErrorBox>}
      <div className="overflow-x-auto rounded-lg border border-line bg-white">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-line bg-slate-50 text-[12px] text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Token</th>
              <th className="px-4 py-2 font-medium">Owner</th>
              <th className="px-4 py-2 font-medium">Access</th>
              <th className="px-4 py-2 font-medium">Last used</th>
              <th className="px-4 py-2 font-medium">Status</th>
              <th className="px-4 py-2" />
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {tokens?.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-6 text-slate-500">
                  Nobody has created an API token.
                </td>
              </tr>
            )}
            {tokens?.map((t) => (
              <tr key={t.id} className={status(t) === "Active" ? "" : "text-slate-400"}>
                <td className="px-4 py-2.5">
                  <div className="font-medium">{t.name}</div>
                  <div className="font-mono text-[12px] text-slate-500">{t.prefix}…</div>
                </td>
                <td className="px-4 py-2.5">{t.owner_name ?? t.owner_email}</td>
                <td className="px-4 py-2.5">{t.scopes.includes("transcripts") ? "Read, transcripts" : "Read"}</td>
                <td className="px-4 py-2.5">{t.last_used_at ? fmtAgo(t.last_used_at, now) : "Never"}</td>
                <td className="px-4 py-2.5">{status(t)}</td>
                <td className="px-4 py-2.5 text-right">
                  {status(t) === "Active" && (
                    <button
                      disabled={busy === t.id}
                      onClick={() => void revoke(t)}
                      className="text-[13px] text-red-700 hover:underline disabled:opacity-50"
                    >
                      Revoke
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function ApiAccessPage() {
  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold">API access</h1>
        <p className="mt-1 text-sm text-slate-600">
          Tokens let other tools (Power BI, scripts, Claude) read data through the API. Revoking a token stops it at once.
        </p>
      </div>
      <AllTokens />
      <IntegrationsCard />
    </div>
  );
}

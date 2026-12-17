"use client";

import { useCallback, useEffect, useState } from "react";
import { Card } from "@/components/Authed";
import { api, errorText, type Integrations } from "@cos/api-client";
import { ErrorBox, btn, input } from "@cos/ui";

/** API tokens, webhooks and the MCP address (admin console: API access). */
export function IntegrationsCard() {
  const [data, setData] = useState<Integrations | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("Claude");
  const [withTranscripts, setWithTranscripts] = useState(false);
  const [shown, setShown] = useState<{ label: string; value: string } | null>(null);
  const [hook, setHook] = useState({ name: "Slack", url: "", format: "slack" as "slack" | "json" });
  const reload = useCallback(() => {
    api
      .integrations()
      .then(setData)
      .catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => {
    let live = true;
    api
      .integrations()
      .then((d) => live && setData(d))
      .catch((e) => live && setError(errorText(e)));
    return () => {
      live = false;
    };
  }, []);
  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(errorText(e));
    }
    reload();
  };
  if (!data) return error ? <ErrorBox>{error}</ErrorBox> : null;
  return (
    <Card title="Integrations">
      <div className="space-y-5 text-sm">
        {error && <ErrorBox>{error}</ErrorBox>}
        {shown && (
          <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-amber-900">
            <p className="font-medium">{shown.label}: copy it now, it won&apos;t be shown again.</p>
            <code className="mt-1 block break-all text-xs">{shown.value}</code>
          </div>
        )}
        <section>
          <h3 className="font-medium">API tokens and MCP</h3>
          <p className="text-xs text-slate-500">
            Read-only access to your meetings, notes, commitments and search for tools such as Claude. MCP server:{" "}
            <code className="break-all">{data.mcp_url}</code> (send the token as a Bearer header).
          </p>
          {data.api_tokens_enabled ? (
            <>
              <ul className="my-2 space-y-1">
                {data.tokens.map((t) => (
                  <li key={t.id} className="flex flex-wrap items-center gap-2">
                    <code>{t.prefix}…</code>
                    <span>{t.name}</span>
                    <span className="text-xs text-slate-500">
                      {t.scopes.join(", ")}
                      {t.expires_at ? ` · expires ${new Date(t.expires_at).toLocaleDateString()}` : ""}
                      {t.last_used_at ? ` · used ${new Date(t.last_used_at).toLocaleDateString()}` : " · never used"}
                    </span>
                    <button className="ml-auto text-xs text-red-700 hover:underline" onClick={() => void run(() => api.revokeToken(t.id))}>
                      Revoke
                    </button>
                  </li>
                ))}
              </ul>
              <div className="flex flex-wrap items-center gap-2">
                <input value={name} onChange={(e) => setName(e.target.value)} className={`${input} w-48`} aria-label="Token name" />
                <label className="flex items-center gap-1 text-xs">
                  <input type="checkbox" checked={withTranscripts} onChange={(e) => setWithTranscripts(e.target.checked)} />
                  include full transcripts
                </label>
                <button
                  className={btn}
                  onClick={() =>
                    void run(async () => {
                      const t = await api.createToken(name, withTranscripts ? ["read", "transcripts"] : ["read"]);
                      setShown({ label: "Your new token", value: t.token });
                    })
                  }
                >
                  Create token
                </button>
              </div>
            </>
          ) : (
            <p className="text-xs text-slate-500">Turned off on this server.</p>
          )}
        </section>
        <section>
          <h3 className="font-medium">Webhooks</h3>
          {!data.webhooks_enabled ? (
            <p className="text-xs text-slate-500">
              Turned off on this server: webhooks send meeting notes outside it. An administrator can enable them (OUTBOUND_WEBHOOKS_ENABLED).
            </p>
          ) : (
            <>
              <p className="text-xs text-slate-500">Posts meeting notes and the weekly digest to Slack or any https endpoint (signed JSON).</p>
              <ul className="my-2 space-y-1">
                {data.webhooks.map((w) => (
                  <li key={w.id} className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{w.name}</span>
                    <span className="truncate text-xs text-slate-500">
                      {w.host} · {w.format} · {w.events.join(", ")}
                      {w.last_status ? ` · last: ${w.last_status}` : ""}
                    </span>
                    <button className="ml-auto text-xs hover:underline" onClick={() => void run(() => api.testWebhook(w.id))}>
                      Send test
                    </button>
                    <button className="text-xs text-red-700 hover:underline" onClick={() => void run(() => api.deleteWebhook(w.id))}>
                      Delete
                    </button>
                  </li>
                ))}
              </ul>
              <div className="flex flex-wrap items-center gap-2">
                <input value={hook.name} onChange={(e) => setHook({ ...hook, name: e.target.value })} className={`${input} w-32`} aria-label="Webhook name" />
                <input value={hook.url} onChange={(e) => setHook({ ...hook, url: e.target.value })} placeholder="https://hooks.slack.com/services/…" className={`${input} min-w-0 flex-1`} aria-label="Webhook URL" />
                <select value={hook.format} onChange={(e) => setHook({ ...hook, format: e.target.value as "slack" | "json" })} className={`${input} w-28`} aria-label="Format">
                  <option value="slack">Slack</option>
                  <option value="json">JSON</option>
                </select>
                <button
                  className={btn}
                  onClick={() =>
                    void run(async () => {
                      const w = await api.createWebhook({ ...hook, events: data.webhook_events });
                      setShown({ label: "Signing secret", value: w.secret });
                      setHook({ ...hook, url: "" });
                    })
                  }
                >
                  Add webhook
                </button>
              </div>
            </>
          )}
        </section>
      </div>
    </Card>
  );
}

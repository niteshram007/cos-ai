"use client";

import { useEffect, useMemo, useState } from "react";
import { api, errorText, type OrgSettingInfo } from "@cos/api-client";
import { Badge, Card, ErrorBox, btn, btnPrimary, fmtAgo, input } from "@cos/ui";

type Value = number | boolean | string[];

const same = (a: Value, b: Value) => JSON.stringify(a) === JSON.stringify(b);
const shown = (v: Value, kind: OrgSettingInfo["kind"]) =>
  kind === "bool" ? (v ? "On" : "Off") : kind === "words" ? (v as string[]).join(", ") || "none" : kind === "money" ? `$${v}` : String(v);

function Field({ s, value, onChange }: { s: OrgSettingInfo; value: Value; onChange: (v: Value) => void }) {
  if (s.kind === "bool")
    return (
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={value as boolean} onChange={(e) => onChange(e.target.checked)} className="h-4 w-4" />
        {value ? "On" : "Off"}
      </label>
    );
  if (s.kind === "words")
    return (
      <textarea
        rows={2}
        value={(value as string[]).join(", ")}
        onChange={(e) => onChange(e.target.value.split(",").map((w) => w.trimStart()))}
        className={input}
        aria-label={s.label}
      />
    );
  return (
    <div className="flex items-center gap-2">
      {s.kind === "money" && <span className="text-sm text-slate-500">$</span>}
      <input
        type="number"
        min={s.min ?? undefined}
        max={s.max ?? undefined}
        step={s.kind === "money" ? 1 : 1}
        value={String(value)}
        onChange={(e) => onChange(e.target.value === "" ? 0 : Number(e.target.value))}
        className={`${input} w-32!`}
        aria-label={s.label}
      />
    </div>
  );
}

export default function SettingsPage() {
  const [settings, setSettings] = useState<OrgSettingInfo[] | null>(null);
  const [draft, setDraft] = useState<Record<string, Value>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const take = (list: OrgSettingInfo[]) => {
    setSettings(list);
    setDraft(Object.fromEntries(list.map((s) => [s.key, s.value])));
  };
  useEffect(() => {
    api
      .adminSettings()
      .then((r) => take(r.settings))
      .catch((err) => setError(errorText(err, "Could not load settings.")));
  }, []);

  const changed = useMemo(
    () => (settings ?? []).filter((s) => draft[s.key] !== undefined && !same(draft[s.key], s.value)),
    [settings, draft],
  );

  const save = async (changes: Record<string, Value | null>, done: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const clean = Object.fromEntries(
        Object.entries(changes).map(([k, v]) => [k, Array.isArray(v) ? v.map((w) => w.trim()).filter(Boolean) : v]),
      );
      const r = await api.adminUpdateSettings(clean);
      take(r.settings);
      setNotice(done);
    } catch (err) {
      setError(errorText(err, "Could not save."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Settings</h1>
        <p className="mt-1 text-sm text-slate-600">
          Organisation-wide settings. A change applies within a minute everywhere, is recorded in Activity, and can be put
          back to the server&apos;s value.
        </p>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      {!settings && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {settings && (
        <Card
          title="Organisation"
          action={
            <div className="flex gap-2">
              <button disabled={busy || changed.length === 0} onClick={() => take(settings)} className={btn}>
                Undo changes
              </button>
              <button
                disabled={busy || changed.length === 0}
                onClick={() =>
                  void save(
                    Object.fromEntries(changed.map((s) => [s.key, draft[s.key]])),
                    `Saved ${changed.length} change${changed.length === 1 ? "" : "s"}.`,
                  )
                }
                className={btnPrimary}
              >
                {busy ? "Saving…" : `Save${changed.length ? ` (${changed.length})` : ""}`}
              </button>
            </div>
          }
        >
          <ul className="divide-y divide-line">
            {settings.map((s) => (
              <li key={s.key} className="grid gap-2 py-4 sm:grid-cols-[1fr_16rem]">
                <div>
                  <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                    {s.label}
                    {s.overridden && <Badge tone="info">changed here</Badge>}
                  </div>
                  <p className="mt-0.5 text-xs text-slate-500">{s.help}</p>
                  {s.overridden && (
                    <p className="mt-1 text-xs text-slate-500">
                      Server value: {shown(s.default, s.kind)}
                      {s.updated_at && ` · changed ${fmtAgo(s.updated_at)}`}
                      {s.updated_by && ` by ${s.updated_by}`} ·{" "}
                      <button
                        disabled={busy}
                        onClick={() => void save({ [s.key]: null }, `${s.label}: back to the server's value.`)}
                        className="underline-offset-2 hover:underline disabled:opacity-40"
                      >
                        Use the server&apos;s value
                      </button>
                    </p>
                  )}
                </div>
                <Field s={s} value={draft[s.key] ?? s.value} onChange={(v) => setDraft({ ...draft, [s.key]: v })} />
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

"use client";

import { useCallback, useEffect, useState } from "react";
import { api, ApiError, errorText, type AiEndpoint, type AiTestResult } from "@cos/api-client";
import { ErrorBox, btn, btnPrimary, input } from "@cos/ui";
import { Dialog } from "@/components/Dialog";
import { keyHint } from "@/components/admin/ai";

function endpointError(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.status === 409) return "An endpoint with this name already exists.";
  if (err instanceof ApiError && err.status === 422 && typeof err.detail === "string") return err.detail;
  return errorText(err, fallback);
}

function TestResult({ result }: { result: AiTestResult | "running" | undefined }) {
  if (!result) return null;
  if (result === "running") return <p className="text-xs text-slate-500">Testing…</p>;
  return (
    <p role="status" className={`text-xs break-words ${result.ok ? "text-emerald-700" : "text-rose-700"}`}>
      {result.ok ? "✓ " : "✗ "}
      {result.message}
    </p>
  );
}

/** Add or edit an endpoint. A blank key field keeps the saved key. */
function EndpointDialog({
  endpoint,
  onClose,
  onSaved,
}: {
  endpoint: AiEndpoint | null;
  onClose: () => void;
  onSaved: (e: AiEndpoint, created: boolean) => void;
}) {
  const [name, setName] = useState(endpoint?.name ?? "");
  const [baseUrl, setBaseUrl] = useState(endpoint?.base_url ?? "");
  const [model, setModel] = useState(endpoint?.model ?? "");
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const [tools, setTools] = useState(endpoint?.tools ?? true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [test, setTest] = useState<AiTestResult | "running" | undefined>();

  const complete = !!name.trim() && !!baseUrl.trim() && !!model.trim();

  const runTest = async () => {
    setTest("running");
    try {
      setTest(
        await api.adminTestAiEndpoint({
          endpoint_id: endpoint?.id,
          base_url: baseUrl.trim(),
          model: model.trim(),
          api_key: key.trim() || undefined,
        }),
      );
    } catch (err) {
      setTest({ ok: false, message: endpointError(err, "Could not test the endpoint.") });
    }
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const fields = { name: name.trim(), base_url: baseUrl.trim(), model: model.trim(), tools };
    try {
      const saved = endpoint
        ? await api.adminUpdateAiEndpoint(endpoint.id, {
            ...fields,
            ...(key.trim() ? { api_key: key.trim() } : removeKey ? { api_key: "" } : {}),
          })
        : await api.adminCreateAiEndpoint({ ...fields, ...(key.trim() ? { api_key: key.trim() } : {}) });
      setKey("");
      onSaved(saved, !endpoint);
    } catch (err) {
      setError(endpointError(err, "Could not save the endpoint."));
    } finally {
      setBusy(false);
    }
  };

  const label = "mb-1 block text-slate-600";
  return (
    <Dialog title={endpoint ? `Edit ${endpoint.name}` : "Add a model endpoint"} onClose={busy ? undefined : onClose} wide>
      <form onSubmit={save} className="grid gap-3">
        <label className="text-sm">
          <span className={label}>Name</span>
          <input
            required
            maxLength={80}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. On-prem Llama"
            className={input}
            autoComplete="off"
            data-autofocus
          />
        </label>
        <label className="text-sm">
          <span className={label}>Base URL</span>
          <input
            required
            type="url"
            maxLength={500}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://10.0.0.5:8000/v1"
            className={`${input} font-mono`}
            autoComplete="off"
            spellCheck={false}
          />
        </label>
        <label className="text-sm">
          <span className={label}>Model</span>
          <input
            required
            maxLength={200}
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder="e.g. meta-llama/Llama-3.3-70B-Instruct"
            className={`${input} font-mono`}
            autoComplete="off"
            spellCheck={false}
          />
        </label>
        <div className="text-sm">
          <label>
            <span className={label}>API key (optional)</span>
            <input
              type="password"
              maxLength={500}
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder={
                endpoint?.has_key && !removeKey ? `Leave blank to keep ${keyHint(endpoint.key_hint)}` : "Only if the server asks for one"
              }
              className={input}
              autoComplete="new-password"
              spellCheck={false}
            />
          </label>
          {endpoint?.has_key && (
            <div className="mt-1 flex flex-wrap gap-x-3 text-xs">
              <button type="button" onClick={() => setRemoveKey(!removeKey)} className="text-rose-700 hover:underline">
                {removeKey ? `Keep ${keyHint(endpoint.key_hint)}` : "Remove key"}
              </button>
              {removeKey && <span className="text-rose-700">The key is removed when you save.</span>}
            </div>
          )}
        </div>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" checked={tools} onChange={(e) => setTools(e.target.checked)} className="mt-1" />
          <span>
            <span className="font-medium">Model can use tools</span>
            <span className="block text-xs text-slate-500">
              Turn off for models without function calling; chat then can&apos;t look up mail, calendar or documents.
            </span>
          </span>
        </label>
        <TestResult result={test} />
        {error && <ErrorBox>{error}</ErrorBox>}
        <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
          <button type="button" onClick={() => void runTest()} disabled={busy || test === "running" || !baseUrl.trim() || !model.trim()} className={btn}>
            Test
          </button>
          <div className="flex gap-2">
            <button type="button" onClick={onClose} disabled={busy} className={btn}>
              Cancel
            </button>
            <button type="submit" disabled={busy || !complete} className={btnPrimary}>
              {busy ? "Saving…" : endpoint ? "Save" : "Add endpoint"}
            </button>
          </div>
        </div>
      </form>
    </Dialog>
  );
}

/** Admin → AI models: the organisation's OpenAI-compatible endpoints. */
export function AiEndpointsAdmin() {
  const [endpoints, setEndpoints] = useState<AiEndpoint[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editing, setEditing] = useState<AiEndpoint | "new" | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [tests, setTests] = useState<Record<string, AiTestResult | "running">>({});

  const load = useCallback(() => {
    api
      .adminAiEndpoints()
      .then((d) => {
        setEndpoints(d.endpoints);
        setError(null);
      })
      .catch((e) => setError(errorText(e, "Could not load the model endpoints.")));
  }, []);
  useEffect(load, [load]);

  const test = async (ep: AiEndpoint) => {
    setTests((t) => ({ ...t, [ep.id]: "running" }));
    let result: AiTestResult;
    try {
      result = await api.adminTestAiEndpoint({ endpoint_id: ep.id });
    } catch (err) {
      result = { ok: false, message: endpointError(err, "Could not test the endpoint.") };
    }
    setTests((t) => ({ ...t, [ep.id]: result }));
  };

  const remove = async (ep: AiEndpoint) => {
    if (
      !window.confirm(
        `Delete "${ep.name}"?\n\nPeople who use it go back to the organisation's Claude account.`,
      )
    )
      return;
    setBusy(ep.id);
    setError(null);
    setNotice(null);
    try {
      const r = await api.adminDeleteAiEndpoint(ep.id);
      const n = r.people_moved_to_org;
      setNotice(
        `Deleted "${ep.name}".${n ? ` ${n} ${n === 1 ? "person goes" : "people go"} back to the organisation's Claude account.` : ""}`,
      );
      load();
    } catch (err) {
      setError(errorText(err, "Could not delete the endpoint."));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">AI models</h1>
          <p className="mt-1 text-sm text-slate-600">
            Chat uses the organisation&apos;s Claude account unless a person is set to Claude with their own API key or to one of
            these endpoints (on the People page, or by themselves in Settings).
          </p>
        </div>
        <button onClick={() => setEditing("new")} className={`${btnPrimary} shrink-0`}>
          Add endpoint
        </button>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {notice && (
        <div role="status" className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Model endpoints</h2>
        <p className="text-sm text-slate-600">
          Point at any OpenAI-compatible server (vLLM, Ollama, LM Studio, llama.cpp). Background work such as meeting notes still
          uses the organisation&apos;s Claude account.
        </p>
        <div className="overflow-x-auto rounded-lg border border-line bg-white">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-line bg-slate-50 text-[12px] whitespace-nowrap text-slate-500">
              <tr>
                <th className="px-4 py-2 font-medium">Name</th>
                <th className="px-4 py-2 font-medium">Model</th>
                <th className="px-4 py-2 font-medium">Base URL</th>
                <th className="px-4 py-2 font-medium">Key</th>
                <th className="px-4 py-2 font-medium">Tool calling</th>
                <th className="px-4 py-2" />
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {!endpoints && !error && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-slate-500">
                    Loading…
                  </td>
                </tr>
              )}
              {endpoints?.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-slate-500">
                    No model endpoints yet.
                  </td>
                </tr>
              )}
              {endpoints?.map((ep) => (
                <tr key={ep.id} className="align-top">
                  <td className="px-4 py-2.5">
                    <div className="font-medium">{ep.name}</div>
                    <div className="mt-0.5 max-w-xs">
                      <TestResult result={tests[ep.id]} />
                    </div>
                  </td>
                  <td title={ep.model} className="max-w-[15rem] truncate px-4 py-2.5 font-mono text-[12.5px]">
                    {ep.model}
                  </td>
                  <td title={ep.base_url} className="max-w-[15rem] truncate px-4 py-2.5 font-mono text-[12.5px] text-slate-600">
                    {ep.base_url}
                  </td>
                  <td className="px-4 py-2.5 whitespace-nowrap">
                    {ep.has_key ? <span className="font-mono text-[12.5px]">{keyHint(ep.key_hint)}</span> : <span className="text-slate-500">No key</span>}
                  </td>
                  <td className="px-4 py-2.5">{ep.tools ? "Yes" : "No"}</td>
                  <td className="px-4 py-2.5 text-right whitespace-nowrap">
                    <div className="flex justify-end gap-3 text-[13px]">
                      <button
                        onClick={() => void test(ep)}
                        disabled={tests[ep.id] === "running"}
                        className="text-slate-700 hover:underline disabled:opacity-50"
                      >
                        Test
                      </button>
                      <button onClick={() => setEditing(ep)} className="text-slate-700 hover:underline">
                        Edit
                      </button>
                      <button
                        onClick={() => void remove(ep)}
                        disabled={busy === ep.id}
                        className="text-red-700 hover:underline disabled:opacity-50"
                      >
                        Delete
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      {editing && (
        <EndpointDialog
          endpoint={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(ep, created) => {
            setEditing(null);
            setError(null);
            setNotice(created ? `Added "${ep.name}". Choose it for people on the People page.` : `Saved "${ep.name}".`);
            setTests((t) => {
              const rest = { ...t };
              delete rest[ep.id];
              return rest;
            });
            load();
          }}
        />
      )}
    </div>
  );
}

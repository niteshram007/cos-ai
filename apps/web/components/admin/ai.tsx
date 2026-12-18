"use client";

import { useState } from "react";
import {
  api,
  errorText,
  type AccessUser,
  type AiChoice,
  type AiChoiceUpdate,
  type AiProviderKind,
  type AiRequest,
  type AiTestResult,
} from "@cos/api-client";
import { ErrorBox, btn, btnPrimary, fmtAgo, input } from "@cos/ui";
import { Dialog } from "@/components/Dialog";

/**
 * A person's AI model (Admin → People, Settings → AI model). The choice is encoded for a
 * <select>/radio value as "org", "anthropic", "custom" or "endpoint:<id>". Keys are write-only:
 * only the last four characters come back, shown as "••••1234".
 */
type EndpointRef = { id: string; name: string; model?: string };

export const ORG_LABEL = "Claude (organisation)";

export const keyHint = (hint: string | null) => (hint ? `••••${hint}` : "a saved key");

export function choiceOf(ai: Pick<AiChoice, "provider" | "endpoint_id">): string {
  return ai.provider === "endpoint" ? `endpoint:${ai.endpoint_id ?? ""}` : ai.provider;
}

function parseChoice(value: string): { provider: AiProviderKind; endpoint_id: string | null } {
  if (value.startsWith("endpoint:")) return { provider: "endpoint", endpoint_id: value.slice("endpoint:".length) || null };
  return { provider: value === "anthropic" || value === "custom" ? value : "org", endpoint_id: null };
}

const sameUrl = (a: string, b: string) => a.trim().replace(/\/+$/, "") === b.trim().replace(/\/+$/, "");

type Labelled = Pick<AiChoice, "provider" | "endpoint_id" | "custom" | "has_key" | "key_hint">;

/**
 * "Claude (organisation)", "Claude · own key ••••1234", the endpoint's name or "Own endpoint:
 * <model> at <base URL>". `mine` words it for the person themselves (Settings).
 */
export function aiLabel(ai: Labelled | undefined, endpoints: EndpointRef[] | null, mine = false): string {
  if (!ai || ai.provider === "org") return mine ? "Organisation Claude" : ORG_LABEL;
  const own = mine ? "your" : "own";
  if (ai.provider === "anthropic") return ai.has_key && ai.key_hint ? `Claude · ${own} key ${keyHint(ai.key_hint)}` : `Claude · ${own} key`;
  if (ai.provider === "custom") {
    const where = ai.custom ? `${ai.custom.model} at ${ai.custom.base_url}` : "not set up";
    return `${mine ? "Your" : "Own"} endpoint: ${where}`;
  }
  const name = endpoints?.find((e) => e.id === ai.endpoint_id)?.name ?? "Model endpoint";
  return ai.has_key ? `${name} · ${own} key ${keyHint(ai.key_hint)}` : name;
}

/** What a pending request asks for, in the same words as `aiLabel`. */
export function requestLabel(req: AiRequest, endpoints: EndpointRef[] | null, mine = false): string {
  return aiLabel(
    {
      provider: req.provider,
      endpoint_id: req.endpoint_id,
      custom:
        req.provider === "custom" ? { base_url: req.base_url ?? "", model: req.model ?? "", tools: req.tools ?? true } : null,
      has_key: req.has_key,
      key_hint: req.key_hint,
    },
    endpoints,
    mine,
  );
}

/**
 * Editing state for a choice + key (+ the person's own endpoint), shared by the admin dialog and
 * Settings. "admin" sets the model directly (a blank key keeps the stored one); "request" asks
 * for a change, so a key is only ever the one typed now.
 */
export function useAiChoiceForm(current: AiChoice, mode: "admin" | "request" = "admin") {
  const [choice, setChoice] = useState(() => choiceOf(current));
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const [baseUrl, setBaseUrl] = useState(() => current.custom?.base_url ?? "");
  const [model, setModel] = useState(() => current.custom?.model ?? "");
  const [tools, setTools] = useState(() => current.custom?.tools ?? true);
  const sel = parseChoice(choice);
  const custom = sel.provider === "custom";
  const url = baseUrl.trim();
  const mdl = model.trim();
  // Same provider and target. A key stays only with the choice (and address) it was entered for.
  const same =
    sel.provider === current.provider &&
    sel.endpoint_id === current.endpoint_id &&
    (!custom || sameUrl(url, current.custom?.base_url ?? ""));
  const customChanged = custom && (mdl !== (current.custom?.model ?? "") || tools !== (current.custom?.tools ?? true));
  const keyKept = mode === "admin" && same && current.has_key && !removeKey;
  const keptHint = keyKept ? current.key_hint : null;
  const typed = sel.provider === "org" ? "" : key.trim();
  const dirty = !same || customChanged || !!typed || removeKey;
  const missing =
    sel.provider === "anthropic" && !typed && !keyKept
      ? mode === "request"
        ? "Enter your Claude API key."
        : "Enter an Anthropic API key."
      : custom && (!url || !mdl)
        ? "Enter the endpoint's base URL and model."
        : sel.provider === "endpoint" && !sel.endpoint_id
          ? "Choose an endpoint."
          : null;

  const body = (): AiChoiceUpdate => {
    const b: AiChoiceUpdate = { provider: sel.provider };
    if (sel.provider === "endpoint") b.endpoint_id = sel.endpoint_id;
    if (custom) Object.assign(b, { base_url: url, model: mdl, tools });
    if (typed) b.api_key = typed;
    else if (mode === "admin" && current.has_key && (removeKey || (!same && sel.provider === current.provider))) b.api_key = "";
    return b;
  };

  return {
    mode,
    choice,
    setChoice: (v: string) => {
      setChoice(v);
      setRemoveKey(false);
    },
    provider: sel.provider,
    same,
    key,
    setKey,
    baseUrl,
    setBaseUrl,
    model,
    setModel,
    tools,
    setTools,
    removeKey,
    setRemoveKey,
    keyKept,
    keptHint,
    storedHint: current.key_hint,
    canRemoveKey: mode === "admin" && same && current.has_key && (sel.provider === "endpoint" || custom),
    dirty,
    missing,
    body,
    /** Forget the typed key (after a save; it is never kept in the page). */
    reset: () => {
      setKey("");
      setRemoveKey(false);
    },
  };
}

export type AiChoiceForm = ReturnType<typeof useAiChoiceForm>;

const fieldLabel = "mb-1 block text-slate-600";

/** Base URL, model and tool use for the person's own OpenAI-compatible endpoint. */
export function AiCustomFields({ form }: { form: AiChoiceForm }) {
  if (form.provider !== "custom") return null;
  return (
    <div className="grid gap-3">
      <label className="text-sm">
        <span className={fieldLabel}>Base URL</span>
        <input
          required
          maxLength={500}
          value={form.baseUrl}
          onChange={(e) => form.setBaseUrl(e.target.value)}
          placeholder="http://192.168.1.20:11434/v1"
          className={`${input} font-mono`}
          autoComplete="off"
          spellCheck={false}
        />
        <span className="mt-1 block text-xs text-slate-500">Any OpenAI-compatible server: Ollama, vLLM, LM Studio, llama.cpp…</span>
      </label>
      <label className="text-sm">
        <span className={fieldLabel}>Model</span>
        <input
          required
          maxLength={200}
          value={form.model}
          onChange={(e) => form.setModel(e.target.value)}
          placeholder="e.g. llama3.1:8b"
          className={`${input} font-mono`}
          autoComplete="off"
          spellCheck={false}
        />
      </label>
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" checked={form.tools} onChange={(e) => form.setTools(e.target.checked)} className="mt-1" />
        <span>
          <span className="font-medium">Model can use tools</span>
          <span className="block text-xs text-slate-500">
            Turn off for models without function calling; chat then can&apos;t look up mail, calendar or documents.
          </span>
        </span>
      </label>
    </div>
  );
}

/** The key input for Claude-with-own-key or an endpoint; nothing for the organisation's Claude. */
export function AiKeyField({
  form,
  anthropicLabel,
  anthropicHelp = "Stored encrypted; nobody can read it back.",
  endpointHelp,
  customHelp = "Only if the server asks for one. Stored encrypted.",
}: {
  form: AiChoiceForm;
  anthropicLabel: string;
  anthropicHelp?: string;
  endpointHelp: string;
  customHelp?: string;
}) {
  if (form.provider === "org") return null;
  const anthropic = form.provider === "anthropic";
  const custom = form.provider === "custom";
  return (
    <div className="text-sm">
      <label>
        <span className={fieldLabel}>{anthropic ? anthropicLabel : "API key (optional)"}</span>
        <input
          type="password"
          value={form.key}
          onChange={(e) => form.setKey(e.target.value)}
          autoComplete="new-password"
          spellCheck={false}
          maxLength={500}
          placeholder={
            form.keyKept
              ? `Leave blank to keep ${keyHint(form.keptHint)}`
              : anthropic
                ? "sk-ant-…"
                : custom
                  ? "Only if the server asks for one"
                  : "Leave blank to use the endpoint's key"
          }
          className={input}
        />
      </label>
      <div className="mt-1 flex flex-wrap items-center gap-x-3 text-xs text-slate-500">
        <span>{anthropic ? anthropicHelp : custom ? customHelp : endpointHelp}</span>
        {form.canRemoveKey && (
          <button type="button" onClick={() => form.setRemoveKey(!form.removeKey)} className="text-rose-700 hover:underline">
            {form.removeKey ? `Keep ${keyHint(form.storedHint)}` : "Remove key"}
          </button>
        )}
        {form.removeKey && <span className="text-rose-700">The key is removed when you save.</span>}
      </div>
    </div>
  );
}

/** ✓/✗ line for a connection test. */
export function TestResult({ result }: { result: AiTestResult | "running" | null | undefined }) {
  if (!result) return null;
  if (result === "running") return <p className="text-xs text-slate-500">Testing…</p>;
  return (
    <p role="status" className={`text-xs break-words ${result.ok ? "text-emerald-700" : "text-rose-700"}`}>
      {result.ok ? "✓ " : "✗ "}
      {result.message}
    </p>
  );
}

const PROVIDER_NAMES: Record<AiProviderKind, string> = {
  org: "Organisation Claude",
  anthropic: "Claude with their own API key",
  endpoint: "Organisation endpoint",
  custom: "Their own endpoint",
};

/** The pending request in the admin dialog: what was asked for, Test / Approve / Reject. */
function PendingRequest({
  user,
  request,
  endpoints,
  busy,
  onDecide,
}: {
  user: AccessUser;
  request: AiRequest;
  endpoints: EndpointRef[] | null;
  busy: boolean;
  onDecide: (approve: boolean) => void;
}) {
  const [test, setTest] = useState<AiTestResult | "running" | null>(null);
  const [now] = useState(() => Date.now());
  const endpoint = endpoints?.find((e) => e.id === request.endpoint_id);
  const rows: [string, React.ReactNode][] = [["Model", PROVIDER_NAMES[request.provider]]];
  if (request.provider === "endpoint")
    rows.push(["Endpoint", endpoint ? `${endpoint.name}${endpoint.model ? ` · ${endpoint.model}` : ""}` : "Not found (deleted?)"]);
  if (request.provider === "custom") {
    rows.push(["Base URL", <span key="u" className="font-mono break-all">{request.base_url}</span>]);
    rows.push(["Model name", <span key="m" className="font-mono break-all">{request.model}</span>]);
    rows.push(["Tools", request.tools === false ? "Off" : "On"]);
  }
  if (request.provider !== "org")
    rows.push(["API key", request.has_key ? <span key="k" className="font-mono">{keyHint(request.key_hint)}</span> : "None"]);
  rows.push(["Requested", `${fmtAgo(request.requested_at, now)} · ${new Date(request.requested_at).toLocaleString()}`]);

  const runTest = async () => {
    setTest("running");
    try {
      setTest(await api.adminTestUserAiRequest(user.id));
    } catch (err) {
      setTest({ ok: false, message: errorText(err, "Could not test the request.") });
    }
  };

  return (
    <section aria-label="Pending AI model request" className="rounded-md border border-amber-200 bg-amber-50/60 p-3 text-sm">
      <h3 className="font-medium text-amber-900">They asked for a different model</h3>
      <dl className="mt-2 grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1 text-[13px]">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-slate-500">{k}</dt>
            <dd className="min-w-0 text-slate-800">{v}</dd>
          </div>
        ))}
      </dl>
      {request.provider === "custom" && (
        <p className="mt-2 text-xs text-amber-800">
          Their own server: chat messages, and what tools return (mail, calendar, documents), will be sent to this address.
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button type="button" onClick={() => void runTest()} disabled={busy || test === "running"} className={btn}>
          Test request
        </button>
        <span className="flex-1" />
        <button type="button" onClick={() => onDecide(false)} disabled={busy} className={`${btn} text-rose-700`}>
          Reject
        </button>
        <button type="button" onClick={() => onDecide(true)} disabled={busy} className={btnPrimary}>
          Approve
        </button>
      </div>
      {test && (
        <div className="mt-2">
          <TestResult result={test} />
        </div>
      )}
    </section>
  );
}

export type AiDecision = "set" | "approved" | "rejected";

/** Admin → People: choose a person's AI model and key (works before they first sign in). */
export function PersonAiDialog({
  user,
  endpoints,
  onClose,
  onSaved,
}: {
  user: AccessUser;
  endpoints: EndpointRef[] | null;
  onClose: () => void;
  onSaved: (ai: AiChoice, how: AiDecision) => void;
}) {
  const current: AiChoice = user.ai ?? {
    provider: "org",
    endpoint_id: null,
    custom: null,
    has_key: false,
    key_hint: null,
    set_by: null,
    request: null,
  };
  const form = useAiChoiceForm(current);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const who = user.name ?? user.email;
  const knownEndpoint = current.provider !== "endpoint" || endpoints?.some((e) => e.id === current.endpoint_id);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (form.missing) {
      setError(form.missing);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const ai = await api.adminSetUserAi(user.id, form.body());
      form.reset();
      onSaved(ai, "set");
    } catch (err) {
      setError(errorText(err, "Could not change the AI model."));
    } finally {
      setBusy(false);
    }
  };

  const decide = async (approve: boolean) => {
    setBusy(true);
    setError(null);
    try {
      const ai = approve ? await api.adminApproveUserAi(user.id) : await api.adminRejectUserAi(user.id);
      onSaved(ai, approve ? "approved" : "rejected");
    } catch (err) {
      setError(errorText(err, approve ? "Could not approve the request." : "Could not reject the request."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      title="AI model"
      description={
        <>
          What chat uses for <span className="font-medium text-slate-700">{who}</span>: now{" "}
          <span className="font-medium text-slate-700">{aiLabel(current, endpoints)}</span>.
          {current.set_by === "user" && " They asked for it and it was approved."}
        </>
      }
      onClose={busy ? undefined : onClose}
      wide
    >
      <div className="grid gap-4">
        {current.request && (
          <PendingRequest user={user} request={current.request} endpoints={endpoints} busy={busy} onDecide={(a) => void decide(a)} />
        )}
        <form onSubmit={save} className="grid gap-4">
          {current.request && <h3 className="text-sm font-medium text-slate-800">Or set it yourself</h3>}
          <label className="text-sm">
            <span className={fieldLabel}>Model</span>
            <select
              value={form.choice}
              onChange={(e) => {
                form.setChoice(e.target.value);
                setError(null);
              }}
              className={input}
              data-autofocus={current.request ? undefined : true}
            >
              <option value="org">Organisation Claude</option>
              <option value="anthropic">Claude with this person&apos;s API key</option>
              {endpoints?.map((ep) => (
                <option key={ep.id} value={`endpoint:${ep.id}`}>
                  {ep.name}
                  {ep.model ? ` · ${ep.model}` : ""}
                </option>
              ))}
              {!knownEndpoint && <option value={choiceOf(current)}>Model endpoint (not found)</option>}
              <option value="custom">Their own endpoint</option>
            </select>
            {endpoints?.length === 0 && (
              <span className="mt-1 block text-xs text-slate-500">Add a model endpoint under AI models to offer one here.</span>
            )}
          </label>
          <AiCustomFields form={form} />
          <AiKeyField
            form={form}
            anthropicLabel="This person's Anthropic API key"
            endpointHelp="Overrides the endpoint's shared key for this person."
          />
          {error && <ErrorBox>{error}</ErrorBox>}
          <div className="flex justify-end gap-2">
            <button type="button" onClick={onClose} disabled={busy} className={btn}>
              Cancel
            </button>
            <button type="submit" disabled={busy || !form.dirty} className={btnPrimary}>
              {busy ? "Saving…" : "Save"}
            </button>
          </div>
        </form>
      </div>
    </Dialog>
  );
}

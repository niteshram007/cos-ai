"use client";

import { useState } from "react";
import { api, errorText, type AccessUser, type AiChoice, type AiChoiceUpdate, type AiProviderKind } from "@cos/api-client";
import { ErrorBox, btn, btnPrimary, input } from "@cos/ui";
import { Dialog } from "@/components/Dialog";

/**
 * A person's AI model (Admin → People, Settings → AI model). The choice is encoded for a
 * <select>/radio value as "org", "anthropic" or "endpoint:<id>". Keys are write-only: only the
 * last four characters come back, shown as "••••1234".
 */
type EndpointRef = { id: string; name: string; model?: string };

export const ORG_LABEL = "Claude (organisation)";

export const keyHint = (hint: string | null) => (hint ? `••••${hint}` : "a saved key");

export function choiceOf(ai: Pick<AiChoice, "provider" | "endpoint_id">): string {
  return ai.provider === "endpoint" ? `endpoint:${ai.endpoint_id ?? ""}` : ai.provider;
}

function parseChoice(value: string): { provider: AiProviderKind; endpoint_id: string | null } {
  if (value.startsWith("endpoint:")) return { provider: "endpoint", endpoint_id: value.slice("endpoint:".length) || null };
  return { provider: value === "anthropic" ? "anthropic" : "org", endpoint_id: null };
}

/** "Claude (organisation)", "Claude · own key ••••1234" or the endpoint's name. */
export function aiLabel(ai: AiChoice | undefined, endpoints: EndpointRef[] | null): string {
  if (!ai || ai.provider === "org") return ORG_LABEL;
  if (ai.provider === "anthropic") return ai.key_hint ? `Claude · own key ${keyHint(ai.key_hint)}` : "Claude · own key";
  const name = endpoints?.find((e) => e.id === ai.endpoint_id)?.name ?? "Model endpoint";
  return ai.has_key ? `${name} · own key ${keyHint(ai.key_hint)}` : name;
}

/** Editing state for a choice + key, shared by the admin dialog and Settings. */
export function useAiChoiceForm(current: AiChoice) {
  const [choice, setChoice] = useState(() => choiceOf(current));
  const [key, setKey] = useState("");
  const [removeKey, setRemoveKey] = useState(false);
  const sel = parseChoice(choice);
  const same = sel.provider === current.provider && sel.endpoint_id === current.endpoint_id;
  // A stored key stays only with the choice it was entered for.
  const keptHint = same && current.has_key && !removeKey ? current.key_hint : null;
  const keyKept = same && current.has_key && !removeKey;
  const typed = sel.provider === "org" ? "" : key.trim();
  const dirty = !same || !!typed || removeKey;
  const missing =
    sel.provider === "anthropic" && !typed && !keyKept
      ? "Enter an Anthropic API key."
      : sel.provider === "endpoint" && !sel.endpoint_id
        ? "Choose an endpoint."
        : null;

  const body = (): AiChoiceUpdate => {
    const b: AiChoiceUpdate = { provider: sel.provider };
    if (sel.provider === "endpoint") b.endpoint_id = sel.endpoint_id;
    if (typed) b.api_key = typed;
    else if (current.has_key && (removeKey || (!same && sel.provider === current.provider))) b.api_key = "";
    return b;
  };

  return {
    choice,
    setChoice: (v: string) => {
      setChoice(v);
      setRemoveKey(false);
    },
    provider: sel.provider,
    same,
    key,
    setKey,
    removeKey,
    setRemoveKey,
    keyKept,
    keptHint,
    storedHint: current.key_hint,
    canRemoveKey: same && current.has_key && sel.provider === "endpoint",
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

/** The key input for Claude-with-own-key or an endpoint; nothing for the organisation's Claude. */
export function AiKeyField({
  form,
  anthropicLabel,
  endpointHelp,
}: {
  form: AiChoiceForm;
  anthropicLabel: string;
  endpointHelp: string;
}) {
  if (form.provider === "org") return null;
  const anthropic = form.provider === "anthropic";
  return (
    <div className="text-sm">
      <label>
        <span className="mb-1 block text-slate-600">
          {anthropic ? anthropicLabel : "API key (optional)"}
        </span>
        <input
          type="password"
          value={form.key}
          onChange={(e) => form.setKey(e.target.value)}
          autoComplete="new-password"
          spellCheck={false}
          maxLength={500}
          placeholder={
            form.keyKept ? `Leave blank to keep ${keyHint(form.keptHint)}` : anthropic ? "sk-ant-…" : "Leave blank to use the endpoint's key"
          }
          className={input}
        />
      </label>
      <div className="mt-1 flex flex-wrap items-center gap-x-3 text-xs text-slate-500">
        <span>{anthropic ? "Stored encrypted; nobody can read it back." : endpointHelp}</span>
        {form.canRemoveKey && (
          <button
            type="button"
            onClick={() => form.setRemoveKey(!form.removeKey)}
            className="text-rose-700 hover:underline"
          >
            {form.removeKey ? `Keep ${keyHint(form.storedHint)}` : "Remove key"}
          </button>
        )}
        {form.removeKey && <span className="text-rose-700">The key is removed when you save.</span>}
      </div>
    </div>
  );
}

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
  onSaved: (ai: AiChoice) => void;
}) {
  const current = user.ai ?? { provider: "org", endpoint_id: null, has_key: false, key_hint: null, set_by: null };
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
      onSaved(ai);
    } catch (err) {
      setError(errorText(err, "Could not change the AI model."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      title="AI model"
      description={
        <>
          What chat uses for <span className="font-medium text-slate-700">{who}</span>.
          {current.set_by === "user" && " They chose the current setting themselves; they can change it again in Settings."}
        </>
      }
      onClose={busy ? undefined : onClose}
      wide
    >
      <form onSubmit={save} className="grid gap-4">
        <label className="text-sm">
          <span className="mb-1 block text-slate-600">Model</span>
          <select
            value={form.choice}
            onChange={(e) => {
              form.setChoice(e.target.value);
              setError(null);
            }}
            className={input}
            data-autofocus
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
          </select>
          {endpoints?.length === 0 && (
            <span className="mt-1 block text-xs text-slate-500">Add a model endpoint under AI models to offer one here.</span>
          )}
        </label>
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
    </Dialog>
  );
}

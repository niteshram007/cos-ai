"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorText, type KnowledgeCategory, type KnowledgeFact } from "@cos/api-client";
import { ErrorBox, btn, btnPrimary, fmtAgo, input } from "@cos/ui";
import { Orb } from "@/components/Orb";
import { IconPin, IconPlus, IconTrash } from "@/components/icons";

const CATS: { key: KnowledgeCategory; label: string; hint: string; tint: string }[] = [
  { key: "preference", label: "Preferences", hint: "How you like things done", tint: "bg-brand-500" },
  { key: "person", label: "People", hint: "Who matters and their roles", tint: "bg-sky-500" },
  { key: "project", label: "Projects", hint: "What you're working on", tint: "bg-emerald-500" },
  { key: "goal", label: "Goals", hint: "What you're aiming for", tint: "bg-amber-400" },
  { key: "fact", label: "Other facts", hint: "Everything else worth knowing", tint: "bg-slate-400" },
];

function FactRow({ fact, onSave, onDelete, onPin }: {
  fact: KnowledgeFact;
  onSave: (content: string) => Promise<void>;
  onDelete: () => void;
  onPin: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(fact.content);
  return (
    <li className="group flex items-start gap-3 rounded-xl px-3 py-2.5 transition hover:bg-slate-50">
      <span className={`mt-2 h-1.5 w-1.5 shrink-0 rounded-full ${fact.pinned ? "bg-brand-600" : "bg-slate-300"}`} aria-hidden="true" />
      <div className="min-w-0 flex-1">
        {editing ? (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              await onSave(text);
              setEditing(false);
            }}
            className="flex gap-2"
          >
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={500} autoFocus aria-label="Edit fact" className={input} />
            <button type="submit" className={btnPrimary} disabled={text.trim().length < 3}>
              Save
            </button>
            <button type="button" className={btn} onClick={() => setEditing(false)}>
              Cancel
            </button>
          </form>
        ) : (
          <button onClick={() => setEditing(true)} className="text-left text-sm text-slate-800 hover:text-slate-950" title="Click to edit">
            {fact.content}
          </button>
        )}
        <div className="mt-0.5 text-[12px] text-slate-500">
          {fact.source === "agent" ? "Learned in conversation" : "Added by you"} · {fmtAgo(fact.updated_at)}
        </div>
      </div>
      {!editing && (
        <div className="flex shrink-0 gap-1 opacity-60 transition group-hover:opacity-100 focus-within:opacity-100">
          <button
            onClick={onPin}
            aria-label={fact.pinned ? "Unpin" : "Pin"}
            title={fact.pinned ? "Pinned: always kept" : "Pin so it's always kept"}
            className={`rounded-lg p-1.5 transition hover:bg-black/[0.05] ${fact.pinned ? "text-brand-600" : "text-slate-400 hover:text-slate-700"}`}
          >
            <IconPin className="h-4 w-4" />
          </button>
          <button onClick={onDelete} aria-label="Forget" title="Forget" className="rounded-lg p-1.5 text-slate-400 transition hover:bg-rose-50 hover:text-rose-600">
            <IconTrash className="h-4 w-4" />
          </button>
        </div>
      )}
    </li>
  );
}

export default function MemoryPage() {
  const [facts, setFacts] = useState<KnowledgeFact[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [content, setContent] = useState("");
  const [category, setCategory] = useState<KnowledgeCategory>("preference");
  const [query, setQuery] = useState("");

  const load = useCallback(() => {
    api
      .memoryFacts()
      .then((r) => setFacts(r.facts))
      .catch((err) => setError(errorText(err, "Could not load memory.")));
  }, []);
  useEffect(load, [load]);

  const guard = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      load();
    } catch (err) {
      setError(errorText(err, "That didn't work."));
    }
  };

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (facts ?? []).filter((f) => !q || f.content.toLowerCase().includes(q));
  }, [facts, query]);

  return (
    <div className="mx-auto max-w-4xl space-y-8">
      <div className="flex items-center gap-4">
        <Orb size={36} />
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Memory</h1>
          <p className="mt-1 text-sm text-slate-500">
            What COS AI knows about you. It learns from your conversations and uses this every time you talk.
            Edit anything, pin what must never be forgotten.
          </p>
        </div>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          guard(async () => {
            await api.addMemory({ content, category });
            setContent("");
          });
        }}
        className="flex flex-col gap-2 rounded-2xl border border-line bg-white p-3 shadow-[0_1px_2px_rgb(0_0_0/0.03)] sm:flex-row"
      >
        <select value={category} onChange={(e) => setCategory(e.target.value as KnowledgeCategory)} aria-label="Category" className={`${input} sm:w-40`}>
          {CATS.map((c) => (
            <option key={c.key} value={c.key}>
              {c.label}
            </option>
          ))}
        </select>
        <input
          value={content}
          onChange={(e) => setContent(e.target.value)}
          maxLength={500}
          placeholder="Teach it something, e.g. “I prefer meetings after 10am”"
          aria-label="New fact"
          className={input}
        />
        <button type="submit" disabled={content.trim().length < 3} className={`${btnPrimary} flex items-center justify-center gap-1.5 whitespace-nowrap`}>
          <IconPlus className="h-4 w-4" /> Remember
        </button>
      </form>

      {error && <ErrorBox>{error}</ErrorBox>}

      {facts && facts.length > 6 && (
        <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search memory" aria-label="Search memory" className={`${input} max-w-xs`} />
      )}

      {!facts && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {facts && facts.length === 0 && (
        <div className="rounded-2xl border border-dashed border-line-strong bg-white/60 p-10 text-center">
          <p className="text-lg font-medium text-slate-800">Nothing remembered yet</p>
          <p className="mt-1 text-sm text-slate-500">Talk to COS AI about how you work, your team and your goals. It will remember.</p>
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        {CATS.map((c) => {
          const group = shown.filter((f) => f.category === c.key);
          if (!group.length) return null;
          return (
            <section key={c.key} className="rounded-2xl border border-line bg-white p-4 shadow-[0_1px_2px_rgb(0_0_0/0.03)]">
              <div className="mb-2 flex items-baseline justify-between gap-2 px-3">
                <h2 className="flex items-center gap-2 text-[15px] font-semibold text-slate-900">
                  <span className={`h-2 w-2 rounded-full ${c.tint}`} aria-hidden="true" />
                  {c.label}
                </h2>
                <span className="text-xs text-slate-500">
                  {group.length} · {c.hint}
                </span>
              </div>
              <ul>
                {group.map((f) => (
                  <FactRow
                    key={f.id}
                    fact={f}
                    onSave={(text) => guard(() => api.editMemory(f.id, { content: text }))}
                    onPin={() => guard(() => api.editMemory(f.id, { pinned: !f.pinned }))}
                    onDelete={() => {
                      if (window.confirm(`Forget “${f.content}”?`)) guard(() => api.deleteMemory(f.id));
                    }}
                  />
                ))}
              </ul>
            </section>
          );
        })}
      </div>
    </div>
  );
}

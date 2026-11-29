"use client";

import { useEffect, useRef, useState } from "react";
import { api, errorText, type LibraryDocument } from "@cos/api-client";
import { fmtAgo } from "@cos/ui";
import { DocIcon, KIND_LABEL, fmtSize } from "@/components/docs";
import { IconSearch, IconX } from "@/components/icons";

/** Pick documents already in the Library to attach to the next message (no upload). */
export function LibraryPicker({
  attached,
  onAttach,
  onClose,
}: {
  /** Document ids already waiting in the composer. */
  attached: string[];
  onAttach: (docs: LibraryDocument[]) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [docs, setDocs] = useState<LibraryDocument[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Map<string, LibraryDocument>>(() => new Map());
  const search = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    search.current?.focus();
    // Return focus to where it came from (the menu item is gone by now, so fall back to "+").
    return () => (before?.isConnected ? before : document.querySelector<HTMLElement>('[aria-label="Attach files"]'))?.focus();
  }, []);

  useEffect(() => {
    let live = true;
    const t = setTimeout(
      () =>
        api
          .documents(query.trim())
          .then((r) => live && (setDocs(r.documents), setError(null)))
          .catch((err) => live && setError(errorText(err, "Could not load your library."))),
      query ? 250 : 0,
    );
    return () => {
      live = false;
      clearTimeout(t);
    };
  }, [query]);

  const toggle = (d: LibraryDocument) =>
    setSelected((s) => {
      const next = new Map(s);
      if (next.has(d.id)) next.delete(d.id);
      else next.set(d.id, d);
      return next;
    });

  // Esc closes; Tab stays inside the dialog.
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onClose();
      return;
    }
    if (e.key !== "Tab" || !dialog.current) return;
    const els = Array.from(dialog.current.querySelectorAll<HTMLElement>("input:not([disabled]), button:not([disabled])"));
    if (!els.length) return;
    const first = els[0];
    const last = els[els.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };

  const count = selected.size;
  return (
    <div className="fixed inset-0 z-[55] flex items-end justify-center sm:items-center sm:p-6" onKeyDown={onKey}>
      <div className="absolute inset-0 animate-fade-in bg-black/25" onClick={onClose} />
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="library-picker-title"
        className="relative flex max-h-[85dvh] w-full animate-fade-up flex-col rounded-t-2xl border border-line bg-white shadow-[0_24px_60px_-20px_rgb(0_0_0/0.35)] sm:max-h-[min(640px,85dvh)] sm:max-w-lg sm:rounded-2xl"
      >
        <div className="flex items-center justify-between gap-2 px-4 pt-4 pb-2">
          <h2 id="library-picker-title" className="text-[15px] font-semibold text-slate-900">
            Choose from Library
          </h2>
          <button onClick={onClose} aria-label="Close" className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-500 hover:bg-black/[0.05] hover:text-slate-800">
            <IconX className="h-4 w-4" />
          </button>
        </div>
        <div className="px-4 pb-3">
          <div className="relative">
            <IconSearch className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              ref={search}
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search names and contents"
              aria-label="Search documents"
              className="w-full rounded-lg border border-line-strong bg-white py-2 pr-3 pl-9 text-sm text-slate-800 placeholder:text-slate-400 focus:border-brand-400 focus:outline-none focus:ring-3 focus:ring-brand-500/15"
            />
          </div>
        </div>
        <div className="min-h-[180px] flex-1 overflow-y-auto border-y border-line">
          {error && <p className="p-4 text-sm text-rose-700">{error}</p>}
          {!docs && !error && <p className="p-4 text-sm text-slate-500">Loading…</p>}
          {docs && docs.length === 0 && (
            <p className="p-6 text-center text-sm text-slate-500">{query ? "Nothing matches." : "Your library is empty. Upload from this computer instead."}</p>
          )}
          <ul className="divide-y divide-line">
            {docs?.map((d) => {
              const already = attached.includes(d.id);
              const checked = already || selected.has(d.id);
              return (
                <li key={d.id}>
                  <label className={`flex items-center gap-3 px-4 py-2.5 transition ${already ? "opacity-60" : "cursor-pointer hover:bg-slate-50"} ${checked && !already ? "bg-brand-50/50" : ""}`}>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={already}
                      onChange={() => toggle(d)}
                      className="h-4 w-4 shrink-0 rounded border-line-strong accent-brand-600"
                    />
                    <DocIcon kind={d.kind} size="sm" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[14px] text-slate-900">{d.filename}</span>
                      <span className="block truncate text-[12px] text-slate-500">
                        {KIND_LABEL[d.kind] ?? "File"} · {fmtSize(d.size_bytes)} · {fmtAgo(d.created_at)}
                        {already ? " · attached" : !d.readable ? " · no readable text" : ""}
                      </span>
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
        </div>
        <div className="flex items-center justify-between gap-2 px-4 py-3">
          <span className="text-[13px] text-slate-500" aria-live="polite">
            {count ? `${count} selected` : "Select one or more"}
          </span>
          <div className="flex gap-2">
            <button onClick={onClose} className="rounded-lg border border-line px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">
              Cancel
            </button>
            <button
              onClick={() => onAttach([...selected.values()])}
              disabled={!count}
              className="rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white transition hover:bg-slate-700 disabled:opacity-40"
            >
              Attach{count ? ` ${count}` : ""}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

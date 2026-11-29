"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText, type LibraryDocument } from "@cos/api-client";
import { ErrorBox, btn, fmtAgo, input } from "@cos/ui";
import { IconDownload, IconPlus, IconSpark, IconTrash } from "@/components/icons";
import { DocIcon, KIND_LABEL, fmtSize } from "@/components/docs";

const ACCEPT = ".pdf,.docx,.xlsx,.txt,.md,.csv,.json,.png,.jpg,.jpeg,.webp,.gif";

export default function LibraryPage() {
  const [docs, setDocs] = useState<LibraryDocument[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(0);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const load = useCallback((q: string) => {
    api
      .documents(q)
      .then((r) => setDocs(r.documents))
      .catch((err) => setError(errorText(err, "Could not load your library.")));
  }, []);

  useEffect(() => {
    const t = setTimeout(() => load(query), query ? 250 : 0);
    return () => clearTimeout(t);
  }, [load, query]);

  const upload = async (files: FileList | File[]) => {
    setError(null);
    const list = Array.from(files);
    setUploading((n) => n + list.length);
    for (const f of list) {
      try {
        await api.uploadDocument(f);
      } catch (err) {
        setError(`${f.name}: ${errorText(err, "upload failed")}`);
      } finally {
        setUploading((n) => n - 1);
      }
    }
    load(query);
  };

  const remove = async (d: LibraryDocument) => {
    if (!window.confirm(`Delete “${d.filename}” from your library? Conversations that used it will no longer see it.`)) return;
    try {
      await api.deleteDocument(d.id);
      load(query);
    } catch (err) {
      setError(errorText(err, "Could not delete."));
    }
  };

  return (
    <div
      className="mx-auto max-w-5xl space-y-6"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes("Files")) {
          e.preventDefault();
          setDragging(true);
        }
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setDragging(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        if (e.dataTransfer.files.length) upload(e.dataTransfer.files);
      }}
    >
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">Library</h1>
          <p className="mt-1 max-w-xl text-sm text-slate-500">
            Documents COS AI can read in any conversation or task. Drop files anywhere on this page.
          </p>
        </div>
        <div className="flex w-full gap-2 sm:w-auto">
          <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search names and contents" aria-label="Search documents" className={`${input} min-w-0 flex-1 sm:w-60`} />
          <button
            onClick={() => fileInput.current?.click()}
            className="flex items-center gap-1.5 whitespace-nowrap rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white transition hover:bg-slate-700"
          >
            <IconPlus className="h-4 w-4" /> Upload
          </button>
          <input
            ref={fileInput}
            type="file"
            multiple
            accept={ACCEPT}
            hidden
            onChange={(e) => {
              if (e.target.files) upload(e.target.files);
              e.target.value = "";
            }}
          />
        </div>
      </div>

      {error && <ErrorBox>{error}</ErrorBox>}

      <div
        className={`rounded-2xl border border-dashed p-5 text-center text-sm transition ${
          dragging ? "border-brand-300 bg-brand-50 text-brand-800" : "border-line-strong text-slate-500"
        }`}
      >
        {uploading > 0
          ? `Uploading ${uploading} file${uploading > 1 ? "s" : ""}…`
          : dragging
            ? "Drop to add to your library"
            : "PDF, Word, Excel, text, CSV, Markdown, JSON and images · up to 25 MB each"}
      </div>

      {!docs && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {docs && docs.length === 0 && (
        <div className="rounded-2xl border border-line bg-white p-10 text-center">
          <p className="text-lg font-medium text-slate-800">{query ? "Nothing matches" : "Your library is empty"}</p>
          <p className="mt-1 text-sm text-slate-500">
            {query ? "Try other words." : "Upload contracts, plans, reports or spreadsheets, then ask about them."}
          </p>
        </div>
      )}

      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {docs?.map((d) => (
          <li
            key={d.id}
            className="group flex flex-col rounded-2xl border border-line bg-white p-4 shadow-[0_1px_2px_rgb(0_0_0/0.03)] transition hover:border-line-strong hover:shadow-[0_4px_14px_-6px_rgb(0_0_0/0.1)]"
          >
            <div className="flex items-start gap-3">
              <DocIcon kind={d.kind} />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium text-slate-900" title={d.filename}>
                  {d.filename}
                </div>
                <div className="mt-0.5 text-[12px] text-slate-500">
                  {KIND_LABEL[d.kind]} · {fmtSize(d.size_bytes)}
                  {d.pages ? ` · ${d.pages} ${d.kind === "xlsx" ? "sheet" : d.kind === "pptx" ? "slide" : "page"}${d.pages > 1 ? "s" : ""}` : ""} · {fmtAgo(d.created_at)}
                </div>
                {!d.readable && <div className="mt-1 text-[12px] text-amber-700">No text could be read from this file</div>}
              </div>
            </div>
            <div className="mt-4 flex items-center gap-2">
              <Link
                href={`/app?doc=${d.id}`}
                className="flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-line bg-slate-50 px-3 py-1.5 text-[13px] font-medium text-slate-700 transition hover:border-line-strong hover:bg-slate-100 hover:text-slate-900"
              >
                <IconSpark className="h-3.5 w-3.5" /> Ask about this
              </Link>
              <a href={api.documentFileUrl(d.id)} className={`${btn} !px-2`} aria-label={`Download ${d.filename}`} title="Download">
                <IconDownload className="h-4 w-4" />
              </a>
              <button onClick={() => remove(d)} className={`${btn} !px-2 hover:!border-rose-200 hover:!text-rose-600`} aria-label={`Delete ${d.filename}`} title="Delete">
                <IconTrash className="h-4 w-4" />
              </button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

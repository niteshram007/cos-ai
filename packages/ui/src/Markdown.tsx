"use client";

import { Fragment } from "react";
import type { Citation } from "@cos/api-client";

// Minimal, safe renderer for the assistant's replies: paragraphs, bullet/numbered lists, **bold**,
// and [[item-id]] citations. Builds React nodes (no innerHTML), so model output cannot inject markup.

const INLINE = /(\*\*[^*]+\*\*|\[\[[0-9a-f-]{36}\]\])/g;

function Inline({
  text,
  citations,
  order,
}: {
  text: string;
  citations: Record<string, Citation>;
  order: string[];
}) {
  return (
    <>
      {text.split(INLINE).map((part, i) => {
        if (part.startsWith("**") && part.endsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
        const m = part.match(/^\[\[([0-9a-f-]{36})\]\]$/);
        if (m) {
          const c = citations[m[1]];
          const n = order.indexOf(m[1]) + 1;
          const title = c ? `${c.subject ?? "(no subject)"}${c.author ? ` — ${c.author}` : ""}` : "Source";
          return (
            <a
              key={i}
              href={c?.web_link ?? undefined}
              target="_blank"
              rel="noreferrer"
              title={title}
              className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-brand-100 px-1 align-super text-[10px] font-medium text-brand-700 no-underline hover:bg-brand-600 hover:text-white"
            >
              {n}
            </a>
          );
        }
        return <Fragment key={i}>{part}</Fragment>;
      })}
    </>
  );
}

export function Markdown({ text, citations }: { text: string; citations: Record<string, Citation> }) {
  // Number citations by first appearance (computed up front; children render later).
  const order = [...new Set([...text.matchAll(/\[\[([0-9a-f-]{36})\]\]/g)].map((m) => m[1]))];
  const blocks: React.ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;

  const flush = () => {
    if (!list) return;
    const Tag = list.ordered ? "ol" : "ul";
    blocks.push(
      <Tag key={blocks.length} className={`my-2 space-y-1 pl-5 ${list.ordered ? "list-decimal" : "list-disc"}`}>
        {list.items.map((item, i) => (
          <li key={i}>
            <Inline text={item} citations={citations} order={order} />
          </li>
        ))}
      </Tag>,
    );
    list = null;
  };

  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      const ordered = !!numbered;
      if (list && list.ordered !== ordered) flush();
      list = list ?? { ordered, items: [] };
      list.items.push((bullet ?? numbered)![1]);
      continue;
    }
    flush();
    if (!line.trim()) continue;
    const heading = line.match(/^#{1,4}\s+(.*)$/);
    blocks.push(
      heading ? (
        <p key={blocks.length} className="mt-3 font-semibold">
          <Inline text={heading[1]} citations={citations} order={order} />
        </p>
      ) : (
        <p key={blocks.length} className="my-2">
          <Inline text={line} citations={citations} order={order} />
        </p>
      ),
    );
  }
  flush();

  const sources = order.map((id) => citations[id]).filter(Boolean);
  return (
    <div className="text-sm leading-relaxed">
      {blocks}
      {sources.length > 0 && (
        <div className="mt-3 border-t border-slate-200 pt-2 text-xs text-slate-500 dark:border-slate-800">
          {sources.map((c, i) => (
            <div key={c.id} className="truncate">
              {i + 1}.{" "}
              <a href={c.web_link ?? undefined} target="_blank" rel="noreferrer" className="hover:underline">
                {c.source === "calendar" ? "📅" : "✉️"} {c.subject ?? "(no subject)"}
              </a>
              {c.author ? ` — ${c.author}` : ""} · {new Date(c.occurred_at).toLocaleDateString()}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

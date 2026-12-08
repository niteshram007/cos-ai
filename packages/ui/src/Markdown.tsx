"use client";

import { Fragment } from "react";
import type { Citation } from "@cos/api-client";

// Minimal, safe renderer for the assistant's replies and reports: headings, paragraphs,
// bullet/numbered lists, fenced code blocks, `inline code`, **bold**, [links](https://…) and
// [[item-id]] citations. Builds React nodes (no innerHTML), so model output cannot inject markup.

const INLINE = /(`[^`\n]+`|\*\*[^*]+\*\*|\*[^*\s][^*\n]*\*|\[\[[0-9a-f-]{36}\]\]|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/g;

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
        if (part.length > 2 && part.startsWith("`") && part.endsWith("`"))
          return (
            <code key={i} className="rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-[0.85em] text-slate-800">
              {part.slice(1, -1)}
            </code>
          );
        if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
        if (part.length > 2 && part.startsWith("*") && part.endsWith("*")) return <em key={i}>{part.slice(1, -1)}</em>;
        const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
        if (link)
          return (
            <a key={i} href={link[2]} target="_blank" rel="noreferrer noopener" className="text-brand-700 underline decoration-brand-300 underline-offset-2 hover:decoration-brand-600">
              {link[1]}
            </a>
          );
        const m = part.match(/^\[\[([0-9a-f-]{36})\]\]$/);
        if (m) {
          const c = citations[m[1]];
          const n = order.indexOf(m[1]) + 1;
          const title = c ? `${c.subject ?? "(no subject)"}${c.author ? ` — ${c.author}` : ""}` : "Source";
          return (
            <a
              key={i}
              href={c?.app_link ?? c?.web_link ?? undefined}
              target={c?.app_link ? undefined : "_blank"}
              rel="noreferrer"
              title={title}
              className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-brand-50 px-1 align-super text-[10px] font-medium text-brand-700 no-underline ring-1 ring-brand-200 hover:bg-brand-600 hover:text-white"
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

const HEADING_CLASS = ["", "mt-5 mb-2 text-lg font-semibold text-slate-900", "mt-5 mb-2 text-base font-semibold text-slate-900", "mt-4 mb-1.5 font-semibold text-slate-900", "mt-3 mb-1 font-semibold text-slate-900"];

export function Markdown({ text, citations }: { text: string; citations: Record<string, Citation> }) {
  // Number citations by first appearance (computed up front; children render later).
  const order = [...new Set([...text.matchAll(/\[\[([0-9a-f-]{36})\]\]/g)].map((m) => m[1]))];
  const blocks: React.ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  let code: string[] | null = null;

  const flush = () => {
    if (!list) return;
    const Tag = list.ordered ? "ol" : "ul";
    blocks.push(
      <Tag key={blocks.length} className={`my-2 space-y-1 pl-5 marker:text-slate-400 ${list.ordered ? "list-decimal" : "list-disc"}`}>
        {list.items.map((item, i) => (
          <li key={i} className="pl-1">
            <Inline text={item} citations={citations} order={order} />
          </li>
        ))}
      </Tag>,
    );
    list = null;
  };

  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    if (/^\s*```/.test(line)) {
      if (code) {
        blocks.push(
          <pre key={blocks.length} className="my-3 overflow-x-auto rounded-xl border border-line bg-slate-50 px-4 py-3 font-mono text-[13px] leading-relaxed text-slate-800">
            <code>{code.join("\n")}</code>
          </pre>,
        );
        code = null;
      } else {
        flush();
        code = [];
      }
      continue;
    }
    if (code) {
      code.push(raw);
      continue;
    }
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
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) {
      blocks.push(<hr key={blocks.length} className="my-4 border-line" />);
      continue;
    }
    blocks.push(
      heading ? (
        <p key={blocks.length} className={HEADING_CLASS[heading[1].length]}>
          <Inline text={heading[2]} citations={citations} order={order} />
        </p>
      ) : (
        <p key={blocks.length} className="my-2">
          <Inline text={line} citations={citations} order={order} />
        </p>
      ),
    );
  }
  flush();
  // An unterminated fence (still streaming): show what has arrived.
  if (code)
    blocks.push(
      <pre key={blocks.length} className="my-3 overflow-x-auto rounded-xl border border-line bg-slate-50 px-4 py-3 font-mono text-[13px] leading-relaxed text-slate-800">
        <code>{(code as string[]).join("\n")}</code>
      </pre>,
    );

  const sources = order.map((id) => citations[id]).filter(Boolean);
  return (
    <div className="text-[15px] leading-relaxed text-slate-800 [overflow-wrap:anywhere] [&_strong]:font-semibold [&_strong]:text-slate-900">
      {blocks}
      {sources.length > 0 && (
        <div className="mt-3 border-t border-line pt-2 text-xs text-slate-500">
          {sources.map((c, i) => (
            <div key={c.id} className="truncate">
              {i + 1}.{" "}
              <a
                href={c.app_link ?? c.web_link ?? undefined}
                target={c.app_link ? undefined : "_blank"}
                rel="noreferrer"
                className="hover:underline"
              >
                {c.source === "transcript" ? "🎙️" : c.source === "calendar" || c.source === "adhoc_meeting" ? "📅" : "✉️"}{" "}
                {c.subject ?? "(no subject)"}
              </a>
              {c.author ? ` — ${c.author}` : ""} · {new Date(c.occurred_at).toLocaleDateString()}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

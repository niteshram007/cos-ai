import type { LibraryDocument } from "@cos/api-client";

type Kind = LibraryDocument["kind"];

export const KIND_LABEL: Record<Kind, string> = {
  pdf: "PDF",
  docx: "Word",
  xlsx: "Excel",
  pptx: "PowerPoint",
  text: "Text",
  image: "Image",
};

export const KIND_TINT: Record<Kind, string> = {
  pdf: "bg-rose-50 text-rose-600",
  docx: "bg-brand-50 text-brand-700",
  xlsx: "bg-emerald-50 text-emerald-700",
  pptx: "bg-orange-50 text-orange-600",
  text: "bg-slate-100 text-slate-600",
  image: "bg-sky-50 text-sky-700",
};

export function fmtSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** A small file-type glyph on a tinted tile. */
export function DocIcon({ kind, size = "md" }: { kind: Kind; size?: "sm" | "md" }) {
  const box = size === "sm" ? "h-8 w-8 rounded-lg" : "h-10 w-10 rounded-lg";
  const icon = size === "sm" ? "h-4 w-4" : "h-5 w-5";
  return (
    <span className={`flex shrink-0 items-center justify-center ${box} ${KIND_TINT[kind] ?? KIND_TINT.text}`} aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className={icon}>
        {kind === "image" ? (
          <>
            <rect x="3.5" y="4.5" width="17" height="15" rx="2.5" />
            <circle cx="9" cy="10" r="1.6" />
            <path d="m20.5 16-4.5-4.5L7 19.5" />
          </>
        ) : kind === "pptx" ? (
          <>
            <rect x="3" y="4" width="18" height="12.5" rx="2" />
            <path d="M12 16.5V20M8.5 20h7M8 12.5v-3M12 12.5v-5M16 12.5V10" />
          </>
        ) : kind === "xlsx" ? (
          <>
            <rect x="4" y="3.5" width="16" height="17" rx="2.5" />
            <path d="M4 9h16M4 14.5h16M10 9v11.5" />
          </>
        ) : (
          <>
            <path d="M6 3.5h8l4 4V20a.5.5 0 0 1-.5.5h-11A.5.5 0 0 1 6 20z" />
            <path d="M14 3.5V8h4M9 12.5h6M9 16h6" />
          </>
        )}
      </svg>
    </span>
  );
}

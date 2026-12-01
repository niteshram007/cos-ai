"use client";

import { useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";
import { IconX } from "@/components/icons";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Accessible modal dialog: rendered over everything (portal), keeps Tab inside, Esc closes it when
 * `onClose` is given, and focus returns to where it was when it closes. Initial focus goes to the
 * first `[data-autofocus]` element, else the first focusable one.
 */
export function Dialog({
  title,
  description,
  onClose,
  children,
  role = "dialog",
  layer = "base",
  wide = false,
}: {
  title: string;
  description?: React.ReactNode;
  /** Omit to make the dialog impossible to dismiss (no close button, Esc ignored). */
  onClose?: () => void;
  children: React.ReactNode;
  role?: "dialog" | "alertdialog";
  /** "top" sits above other dialogs (the "Confirm it's you" check can open over one). */
  layer?: "base" | "top";
  wide?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const descId = useId();

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const el = ref.current;
    const target = el?.querySelector<HTMLElement>("[data-autofocus]") ?? el?.querySelector<HTMLElement>(FOCUSABLE) ?? el;
    target?.focus();
    return () => {
      if (previous && document.contains(previous)) previous.focus();
    };
  }, []);

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      onClose?.();
      return;
    }
    if (e.key !== "Tab" || !ref.current) return;
    const els = Array.from(ref.current.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((x) => x.offsetParent !== null);
    if (!els.length) {
      e.preventDefault();
      return;
    }
    const first = els[0];
    const last = els[els.length - 1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };

  return createPortal(
    <div
      className={`fixed inset-0 ${layer === "top" ? "z-[80]" : "z-[70]"} flex items-end justify-center sm:items-center sm:p-6`}
      onKeyDown={onKey}
    >
      <div className="absolute inset-0 animate-fade-in bg-black/25" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        role={role}
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descId : undefined}
        tabIndex={-1}
        className={`relative flex max-h-[92dvh] w-full animate-fade-up flex-col overflow-y-auto rounded-t-2xl border border-line bg-white p-5 shadow-[0_24px_60px_-20px_rgb(0_0_0/0.35)] focus:outline-none sm:rounded-2xl ${
          wide ? "sm:max-w-lg" : "sm:max-w-md"
        }`}
      >
        <div className="mb-1 flex items-start justify-between gap-2">
          <h2 id={titleId} className="text-[16px] font-semibold tracking-tight text-slate-900">
            {title}
          </h2>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="Close"
              className="-mt-1 -mr-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-slate-500 hover:bg-black/[0.05] hover:text-slate-800"
            >
              <IconX className="h-4 w-4" />
            </button>
          )}
        </div>
        {description && (
          <div id={descId} className="mb-4 text-sm text-slate-500">
            {description}
          </div>
        )}
        {children}
      </div>
    </div>,
    document.body,
  );
}

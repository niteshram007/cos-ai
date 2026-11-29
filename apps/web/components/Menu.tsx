"use client";

import { useEffect, useId, useRef, useState } from "react";

export type MenuItem =
  | { label: string; onSelect: () => void; icon?: React.ReactNode; danger?: boolean; disabled?: boolean }
  | { label: string; note: true; icon?: React.ReactNode };

/**
 * A small accessible dropdown: click or Enter opens it, arrows move between items, Esc or a click
 * outside closes it and returns focus to the trigger.
 */
export function Menu({
  label,
  trigger,
  items,
  align = "left",
  direction = "down",
  className = "relative",
  triggerClassName = "",
  menuClassName = "",
}: {
  label: string;
  trigger: React.ReactNode;
  items: MenuItem[];
  align?: "left" | "right";
  direction?: "down" | "up";
  /** Wrapper classes; must position it (relative by default) so the menu can anchor to it. */
  className?: string;
  triggerClassName?: string;
  menuClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    // Focus the first item once rendered.
    requestAnimationFrame(() => list.current?.querySelector<HTMLButtonElement>("[role=menuitem]:not([disabled])")?.focus());
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) button.current?.focus();
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      close(true);
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const els = Array.from(list.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]:not([disabled])") ?? []);
    const at = els.indexOf(document.activeElement as HTMLButtonElement);
    const next = e.key === "ArrowDown" ? (at + 1) % els.length : (at - 1 + els.length) % els.length;
    els[next]?.focus();
  };

  return (
    <div ref={wrap} className={className} onKeyDown={open ? onKey : undefined}>
      <button
        ref={button}
        type="button"
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={(e) => {
          e.stopPropagation();
          setOpen((o) => !o);
        }}
        className={triggerClassName}
      >
        {trigger}
      </button>
      {open && (
        <div
          ref={list}
          id={id}
          role="menu"
          aria-label={label}
          className={`absolute z-50 min-w-44 animate-fade-in rounded-xl border border-line bg-white p-1 shadow-[0_12px_32px_-8px_rgb(0_0_0/0.18),0_2px_6px_rgb(0_0_0/0.05)] ${
            align === "right" ? "right-0" : "left-0"
          } ${direction === "up" ? "bottom-full mb-1.5" : "top-full mt-1.5"} ${menuClassName}`}
        >
          {items.map((item) =>
            "note" in item ? (
              <div key={item.label} className="flex items-center gap-2.5 px-2.5 py-2 text-xs text-slate-500">
                {item.icon}
                {item.label}
              </div>
            ) : (
              <button
                key={item.label}
                type="button"
                role="menuitem"
                disabled={item.disabled}
                onClick={(e) => {
                  e.stopPropagation();
                  close(false);
                  item.onSelect();
                }}
                className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm transition focus:outline-none disabled:opacity-40 ${
                  item.danger ? "text-rose-600 hover:bg-rose-50 focus-visible:bg-rose-50" : "text-slate-700 hover:bg-slate-100 focus-visible:bg-slate-100"
                }`}
              >
                {item.icon}
                {item.label}
              </button>
            ),
          )}
        </div>
      )}
    </div>
  );
}

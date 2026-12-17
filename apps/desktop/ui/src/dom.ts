import { brandMarkSvg } from "./brand";
// Tiny DOM helpers. Text always goes through textContent, so runtime or server data can never
// inject markup into the page.

type Attrs = Record<string, string | boolean | number | ((e: Event) => void) | undefined | null>;
type Child = Node | string | null | undefined | false;

export function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs: Attrs = {},
  ...children: Child[]
): HTMLElementTagNameMap[K] {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2).toLowerCase(), value as EventListener);
    } else if (key === "class") {
      el.className = String(value);
    } else if (value === true) {
      el.setAttribute(key, "");
    } else {
      el.setAttribute(key, String(value));
    }
  }
  for (const child of children) {
    if (child == null || child === false) continue;
    el.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return el;
}

export function clear(el: Element): void {
  while (el.firstChild) el.removeChild(el.firstChild);
}

export function fmtTime(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const sameDay = d.toDateString() === new Date().toDateString();
  return sameDay
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
    : d.toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** Accessible modal dialog built on <dialog>. Resolves true when confirmed. */
export function confirmDialog(opts: {
  title: string;
  body: (Node | string)[];
  confirmLabel: string;
  danger?: boolean;
}): Promise<boolean> {
  return new Promise((resolve) => {
    const dialog = h("dialog", { class: "modal", "aria-labelledby": "modal-title" });
    const close = (result: boolean) => {
      dialog.close();
      dialog.remove();
      resolve(result);
    };
    dialog.append(
      h("h2", { id: "modal-title" }, opts.title),
      h("div", { class: "modal-body" }, ...opts.body),
      h(
        "div",
        { class: "modal-actions" },
        h("button", { class: "btn", type: "button", onclick: () => close(false) }, "Cancel"),
        h(
          "button",
          { class: opts.danger ? "btn btn-danger" : "btn btn-primary", type: "button", onclick: () => close(true) },
          opts.confirmLabel,
        ),
      ),
    );
    dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      close(false);
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

/** The agent's presence orb (pure CSS; see .orb in styles.css). */
let markCount = 0;

/** The Chief of Staff mark (see brand.ts); the state classes tint and animate it. */
export function orb(size = 28, state: "idle" | "live" | "stopped" | "offline" = "idle"): HTMLSpanElement {
  const el = h("span", {
    class: `orb${state === "idle" ? "" : ` is-${state}`}`,
    "aria-hidden": "true",
    style: `--size:${size}px`,
  });
  // Static markup generated from our own SVG (no user input).
  el.innerHTML = brandMarkSvg(`mark${++markCount}`, size, "orb-glow");
  return el;
}

export function setOrbState(el: HTMLElement, state: "idle" | "live" | "stopped" | "offline"): void {
  el.classList.remove("is-live", "is-stopped", "is-offline");
  if (state !== "idle") el.classList.add(`is-${state}`);
}

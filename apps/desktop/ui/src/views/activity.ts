import { runtime, type Activity } from "../api";
import { clear, fmtTime, h } from "../dom";
import type { View } from "../shared";

const POLL_MS = 3000;

const AREA: Record<string, string> = { fs: "Files", doc: "Documents", browser: "Browser", app: "Apps", screen: "Screen", shell: "Command" };

/** "fs_move" -> "Files · Move": plain words instead of internal tool names. */
function actionLabel(tool: string): string {
  const [head, ...rest] = tool.split("_");
  const verb = rest.join(" ");
  const area = AREA[head];
  if (!area) return tool.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
  return verb ? `${area} · ${verb.replace(/^./, (c) => c.toUpperCase())}` : area;
}

/** Thumbnails are immutable per activity row, so cache the data URLs for the app's lifetime. */
const thumbCache = new Map<string, Promise<string | null>>();

function thumbnail(id: string): Promise<string | null> {
  let p = thumbCache.get(id);
  if (!p) {
    p = runtime.thumbnail(id).catch(() => null);
    thumbCache.set(id, p);
  }
  return p;
}

export function activityView(): View {
  const list = h("ol", { class: "activity", "aria-live": "polite" });
  const message = h("p", { class: "muted", role: "status" }, "Loading…");
  let lastKey = "";
  let timer: number | undefined;
  let disposed = false;

  const row = (a: Activity) => {
    const img = h("img", { class: "thumb", alt: "", hidden: true, width: 96, height: 60 });
    if (a.hasThumbnail) {
      void thumbnail(a.id).then((src) => {
        if (src) {
          img.src = src;
          img.alt = `Screenshot taken during: ${a.summary}`;
          img.hidden = false;
        }
      });
    }
    const state = a.ok === false ? "failed" : a.ok === true ? "done" : "";
    return h(
      "li",
      { class: `activity-row ${state ? `activity-${state}` : ""}` },
      img,
      h(
        "div",
        { class: "activity-text" },
        h(
          "div",
          { class: "activity-head" },
          h("span", { class: "tool-name" }, actionLabel(a.tool)),
          state ? h("span", { class: `tag tag-${state}` }, state) : null,
          h("time", { datetime: a.ts ?? "" }, fmtTime(a.ts)),
        ),
        h("p", { class: "summary" }, a.summary),
        a.error ? h("p", { class: "error small" }, a.error) : null,
      ),
    );
  };

  const load = async () => {
    try {
      const items = await runtime.activity(50);
      const key = items.map((a) => `${a.id}:${a.ok}`).join(",");
      if (key !== lastKey) {
        lastKey = key;
        clear(list);
        for (const item of items) list.append(row(item));
      }
      message.textContent = items.length ? "" : "Nothing has run on this computer yet.";
    } catch (err) {
      message.textContent = `Could not load activity: ${String(err)}`;
    } finally {
      if (!disposed) timer = window.setTimeout(load, POLL_MS);
    }
  };
  void load();

  return {
    el: h(
      "section",
      { class: "view", "aria-labelledby": "activity-title" },
      h("h1", { id: "activity-title" }, "Activity"),
      h("p", { class: "lead" }, "What the assistant did on this computer in the last 7 days. This record stays on this computer."),
      message,
      list,
    ),
    dispose: () => {
      disposed = true;
      window.clearTimeout(timer);
    },
  };
}

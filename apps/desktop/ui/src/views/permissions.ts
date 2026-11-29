import { open } from "@tauri-apps/plugin-dialog";
import { openUrl } from "@tauri-apps/plugin-opener";

import { runtime, type Level, type Risk, type Settings, type ToolSpec } from "../api";
import { clear, confirmDialog, h } from "../dom";
import { FLOOR_CATEGORIES, LEVEL_LABELS, type Ctx, type View } from "../shared";

const RISK_GROUPS: { risk: Risk; title: string; hint: string }[] = [
  { risk: "read", title: "Read", hint: "Look at files, pages and the screen. No changes." },
  { risk: "draft", title: "Draft", hint: "Create things in your workspace folder." },
  { risk: "act", title: "Act", hint: "Change, move or send things." },
];

const MAC_PANES = [
  {
    label: "Accessibility",
    why: "lets the agent click and type when computer control is on",
    url: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
  },
  {
    label: "Screen Recording",
    why: "lets the agent see the screen when computer control is on",
    url: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
  },
  {
    label: "Automation",
    why: "lets the agent script apps you approve",
    url: "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
  },
];

export function permissionsView(ctx: Ctx): View {
  const root = h("section", { class: "view", "aria-labelledby": "perm-title" });
  const body = h("div", {}, h("p", { class: "muted" }, "Loading…"));
  const message = h("p", { class: "muted", role: "status" });
  root.append(
    h("h1", { id: "perm-title" }, "Permissions"),
    h(
      "p",
      { class: "lead" },
      "These limits are enforced on this computer, even if the cloud asks for more.",
    ),
    message,
    body,
  );

  let settings: Settings | null = null;
  let tools: ToolSpec[] = [];

  const save = async (next: Settings) => {
    try {
      settings = await runtime.saveSettings(next);
      message.textContent = "Saved.";
    } catch (err) {
      message.textContent = `Could not save: ${String(err)}`;
    }
    render();
  };

  const levelOf = (tool: ToolSpec): Level =>
    tool.floor ? "ask" : (settings?.autonomy[tool.name] ?? tool.autonomy ?? "ask");

  const folders = () => {
    if (!settings) return h("div");
    const s = settings;
    const list = h("ul", { class: "list" });
    list.append(
      h("li", {}, h("span", { class: "path" }, s.workspace), h("span", { class: "tag" }, "workspace")),
    );
    for (const folder of s.granted_folders) {
      list.append(
        h(
          "li",
          {},
          h("span", { class: "path" }, folder),
          h(
            "button",
            {
              class: "btn btn-small",
              type: "button",
              "aria-label": `Remove ${folder}`,
              onclick: () => save({ ...s, granted_folders: s.granted_folders.filter((f) => f !== folder) }),
            },
            "Remove",
          ),
        ),
      );
    }
    const add = h(
      "button",
      {
        class: "btn",
        type: "button",
        onclick: async () => {
          const picked = await open({ directory: true, multiple: false, title: "Grant a folder to COS AI" });
          const path = Array.isArray(picked) ? picked[0] : picked;
          if (path && !s.granted_folders.includes(path)) {
            await save({ ...s, granted_folders: [...s.granted_folders, path] });
          }
        },
      },
      "Grant a folder…",
    );
    return h(
      "div",
      { class: "card" },
      h("h2", {}, "Folders"),
      h("p", { class: "hint" }, "The agent can only read and write inside these folders. New files go to the workspace."),
      list,
      add,
    );
  };

  const autonomy = () => {
    if (!settings) return h("div");
    const s = settings;
    const card = h("div", { class: "card" }, h("h2", {}, "What the agent may do on its own"));
    for (const group of RISK_GROUPS) {
      const groupTools = tools.filter((t) => t.risk_level === group.risk);
      if (!groupTools.length) continue;
      card.append(h("h3", {}, group.title), h("p", { class: "hint" }, group.hint));
      const table = h("div", { class: "tool-list", role: "list" });
      for (const tool of groupTools) {
        const id = `lvl-${tool.name}`;
        const select = h("select", { id });
        for (const level of ["auto", "ask_once", "ask", "off"] as Level[]) {
          select.append(h("option", { value: level, selected: levelOf(tool) === level }, LEVEL_LABELS[level]));
        }
        select.addEventListener("change", () =>
          save({ ...s, autonomy: { ...s.autonomy, [tool.name]: select.value as Level } }),
        );
        table.append(
          h(
            "div",
            { class: "tool-row", role: "listitem" },
            h(
              "label",
              { for: id },
              h("span", { class: "tool-name" }, tool.name),
              tool.floor ? h("span", { class: "tag tag-floor" }, "always asks") : null,
              h("span", { class: "hint block" }, tool.description),
            ),
            tool.floor ? h("span", { class: "locked" }, "Ask every time") : select,
          ),
        );
      }
      card.append(table);
    }
    if (!tools.some((t) => t.name === "computer")) {
      card.append(
        h(
          "p",
          { class: "hint" },
          "Computer control (seeing the screen, clicking and typing) isn't available here: no display was found, or the OS hasn't granted access yet. Files, documents and browser tools still work.",
        ),
      );
    }
    return card;
  };

  const unhinged = () => {
    if (!settings) return h("div");
    const s = settings;
    const toggle = h("input", { type: "checkbox", id: "unhinged", role: "switch", checked: s.unhinged });
    toggle.addEventListener("change", async () => {
      if (toggle.checked) {
        const floorTools = tools.filter((t) => t.floor).map((t) => t.name);
        const ok = await confirmDialog({
          title: "Turn on Unhinged mode?",
          body: [
            h("p", {}, "Every tool that is not switched off will run without asking — including actions that change files, apps and web pages."),
            h("p", {}, "These always ask, no matter what:"),
            h("ul", {}, ...FLOOR_CATEGORIES.map((c) => h("li", {}, c))),
            floorTools.length ? h("p", { class: "hint" }, `Floor tools on this computer: ${floorTools.join(", ")}`) : "",
            h("p", {}, "The kill switch keeps working. You can turn this off at any time."),
          ],
          confirmLabel: "Turn on Unhinged mode",
          danger: true,
        });
        if (!ok) {
          toggle.checked = false;
          return;
        }
      }
      await save({ ...s, unhinged: toggle.checked });
    });
    return h(
      "div",
      { class: `card ${s.unhinged ? "card-danger" : ""}` },
      h("h2", {}, "Unhinged mode"),
      h(
        "div",
        { class: "switch-row" },
        toggle,
        h("label", { for: "unhinged" }, s.unhinged ? "On — non-floor tools run without asking" : "Off"),
      ),
    );
  };

  const macChecklist = () => {
    if (ctx.platform !== "macos") return null;
    const list = h("ul", { class: "list" });
    for (const pane of MAC_PANES) {
      list.append(
        h(
          "li",
          {},
          h("span", {}, h("strong", {}, pane.label), ` — ${pane.why}`),
          h("button", { class: "btn btn-small", type: "button", onclick: () => void openUrl(pane.url) }, "Open settings"),
        ),
      );
    }
    return h(
      "div",
      { class: "card" },
      h("h2", {}, "macOS permissions"),
      h("p", { class: "hint" }, "macOS asks you to grant these in System Settings → Privacy & Security. Enable COS AI in each pane you want to use."),
      list,
    );
  };

  function render() {
    clear(body);
    body.append(unhinged(), folders(), autonomy());
    const mac = macChecklist();
    if (mac) body.append(mac);
  }

  void (async () => {
    try {
      [settings, tools] = await Promise.all([runtime.settings(), runtime.tools()]);
      render();
    } catch (err) {
      clear(body);
      body.append(h("p", { class: "error" }, `Could not load settings: ${String(err)}`));
    }
  })();

  return { el: root };
}

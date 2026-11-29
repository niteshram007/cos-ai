import "./devmock"; // browser preview only (dev mode outside Tauri); must run first
import "./styles.css";

import { listen } from "@tauri-apps/api/event";

import { runtime, shell, type Status } from "./api";
import { clear, h, orb, setOrbState } from "./dom";
import type { Ctx, Route, View } from "./shared";
import { checkForUpdates, UPDATE_INTERVAL_MS } from "./updates";
import { aboutView } from "./views/about";
import { activityView } from "./views/activity";
import { homeView } from "./views/home";
import { pairView } from "./views/pair";
import { permissionsView } from "./views/permissions";

const STATUS_POLL_MS = 2000;
const NAV: { route: Route; label: string }[] = [
  { route: "home", label: "Home" },
  { route: "permissions", label: "Permissions" },
  { route: "activity", label: "Activity" },
  { route: "about", label: "About" },
];

const app = document.getElementById("app")!;
const nav = h("nav", { class: "nav", "aria-label": "Main" });
const main = h("main", { id: "main", tabindex: -1 });
const offline = h("div", { class: "banner banner-warn", role: "status", hidden: true }, "Starting the agent runtime…");
app.append(nav, offline, main);

let status: Status | null = null;
let runtimeUp = false;
let view: View | null = null;
let current: Route | null = null;

function routeFromHash(): Route {
  const r = location.hash.replace(/^#\/?/, "") as Route;
  return ["home", "permissions", "activity", "about", "pair"].includes(r) ? r : "home";
}

const brandOrb = orb(26);
const brand = h("a", { class: "brand", href: "#/home", "aria-label": "COS AI home" }, brandOrb, h("span", { class: "brand-text" }, "COS AI"));

function renderNav(active: Route) {
  clear(nav);
  const paired = Boolean(status?.paired);
  nav.hidden = !paired;
  setOrbState(
    brandOrb,
    status?.halted ? "stopped" : status?.computer_control_active ? "live" : status && !status.connected ? "offline" : "idle",
  );
  nav.append(brand);
  for (const item of NAV) {
    nav.append(
      h(
        "a",
        { href: `#/${item.route}`, class: item.route === active ? "active" : "", "aria-current": item.route === active ? "page" : null },
        item.label,
      ),
    );
  }
  if (status?.halted) nav.append(h("span", { class: "tag tag-failed nav-tag" }, "stopped"));
}

function show(route: Route, ctx: Ctx, force = false) {
  // Until paired, only the pair and about screens make sense.
  if (status && !status.paired && route !== "about") route = "pair";
  if (status?.paired && route === "pair") route = "home";
  if (!force && route === current && view) return;
  view?.dispose?.();
  current = route;
  view =
    route === "pair" ? pairView(ctx)
    : route === "permissions" ? permissionsView(ctx)
    : route === "activity" ? activityView()
    : route === "about" ? aboutView(ctx)
    : homeView(ctx);
  clear(main);
  main.append(view.el);
  renderNav(route);
  if (location.hash !== `#/${route}`) history.replaceState(null, "", `#/${route}`);
}

async function boot() {
  const platform = await shell.platform().catch(() => "linux");
  document.documentElement.dataset.platform = platform;

  const ctx: Ctx = {
    status: () => status,
    platform,
    navigate: (route) => {
      location.hash = `#/${route}`;
      show(route, ctx);
    },
    refresh: async () => {
      try {
        const next = await runtime.status();
        const pairedChanged = Boolean(next.paired) !== Boolean(status?.paired);
        status = next;
        runtimeUp = true;
        offline.hidden = true;
        if (pairedChanged) show(routeFromHash(), ctx, true);
        view?.update?.(status);
        if (current) renderNav(current);
      } catch {
        runtimeUp = false;
        offline.hidden = false;
      }
    },
  };

  window.addEventListener("hashchange", () => show(routeFromHash(), ctx));
  // The shell asks for a screen when the workspace window navigates to /__desktop/<action>.
  await listen<string>("navigate", (e) => {
    const route = e.payload as Route;
    if (["home", "permissions", "activity", "about", "pair"].includes(route)) ctx.navigate(route);
  });
  await listen("runtime-ready", () => void ctx.refresh());
  await listen("runtime-stopped", () => {
    runtimeUp = false;
    offline.hidden = false;
  });

  await ctx.refresh();
  show(routeFromHash(), ctx, true);

  const poll = async () => {
    await ctx.refresh();
    window.setTimeout(poll, runtimeUp ? STATUS_POLL_MS : STATUS_POLL_MS / 2);
  };
  window.setTimeout(poll, STATUS_POLL_MS);

  // Updates: once shortly after launch, then every 6 hours. Never installs without asking.
  window.setTimeout(() => void checkForUpdates({ quiet: true }), 10_000);
  window.setInterval(() => void checkForUpdates({ quiet: true }), UPDATE_INTERVAL_MS);
}

void boot();

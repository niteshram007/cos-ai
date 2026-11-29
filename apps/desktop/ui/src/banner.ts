// The computer-control banner. This window has no IPC capability; it is static text only.
import "./banner.css";

const ua = navigator.userAgent;
const shortcut = /Mac/.test(ua) ? "⌘⇧Esc" : /Windows/.test(ua) ? "Ctrl+Alt+Esc" : "Ctrl+Shift+Esc";
document.getElementById("shortcut")!.textContent = shortcut;

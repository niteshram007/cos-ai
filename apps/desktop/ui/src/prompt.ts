// "<meeting> started. Record it?" (auto-record in Ask mode). This window may call only two
// commands: read the question the shell is showing, and answer it. The meeting the answer
// applies to is held by the shell, not chosen here.
import { invoke } from "@tauri-apps/api/core";
import "./prompt.css";

type Prompt = { key: string; title: string; external: boolean } | null;

const title = document.getElementById("title")!;
const detail = document.getElementById("detail")!;
const yes = document.getElementById("yes") as HTMLButtonElement;
const no = document.getElementById("no") as HTMLButtonElement;

function show(p: Prompt): void {
  yes.disabled = no.disabled = false;
  if (!p) return;
  title.textContent = `“${p.title}” has started`;
  detail.textContent = p.external
    ? "Record it? People from outside your organisation are invited: tell everyone first."
    : "Record it? Let everyone on the call know if you do.";
}

async function answer(accept: boolean): Promise<void> {
  yes.disabled = no.disabled = true;
  try {
    await invoke("answer_record_prompt", { accept });
  } catch {
    yes.disabled = no.disabled = false;
  }
}

// Clicks only: no keyboard shortcut, in case the window ever takes focus while you type.
yes.addEventListener("click", () => void answer(true));
no.addEventListener("click", () => void answer(false));

// The shell pushes each new question; the page also asks when it loads or is shown again.
(window as unknown as { cosPrompt: (p: Prompt) => void }).cosPrompt = show;
const refresh = () => void invoke<Prompt>("record_prompt_info").then(show).catch(() => {});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
refresh();

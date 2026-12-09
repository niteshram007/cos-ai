import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const here = fileURLToPath(new URL(".", import.meta.url));

// The UI is bundled into the app (no remote code). Three pages: the main window, the
// "agent is driving" banner window and the "record this meeting?" prompt.
export default defineConfig({
  root: resolve(here, "ui"),
  clearScreen: false,
  server: { port: 1420, strictPort: true, host: "127.0.0.1" },
  envPrefix: ["VITE_", "TAURI_ENV_"],
  build: {
    outDir: resolve(here, "dist"),
    emptyOutDir: true,
    target: "es2022",
    sourcemap: false,
    rollupOptions: {
      input: {
        main: resolve(here, "ui/index.html"),
        banner: resolve(here, "ui/banner.html"),
        prompt: resolve(here, "ui/prompt.html"),
      },
    },
  },
});

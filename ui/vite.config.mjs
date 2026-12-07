import { defineConfig } from "vite";

// The board serves the built files at /ui/assets (web.py). The board's Content Security Policy allows no inline
// script, so the build must not add the module-preload script.
// The build goes into the board package, so that the wheel holds the pages.
export default defineConfig({
  base: "/ui/",
  build: { outDir: "../gemba/pages/dist", emptyOutDir: true, modulePreload: { polyfill: false } },
});

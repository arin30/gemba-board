import { defineConfig } from "vite";

// The board serves the built files at /ui/assets (web.py). The board's Content Security Policy allows no inline
// script, so the build must not add the module-preload script.
export default defineConfig({ base: "/ui/", build: { modulePreload: { polyfill: false } } });

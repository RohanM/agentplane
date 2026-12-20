import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: { "/api": "http://127.0.0.1:7777" },
  },
  build: {
    rolldownOptions: {
      onLog(level, log, handler) {
        // React Flow bundles the React Compiler runtime, whose "use no memo"
        // directive speaks only to the compiler and means nothing in a bundle.
        if (log.code === "MODULE_LEVEL_DIRECTIVE" && log.id?.includes("react-compiler-runtime")) return;
        handler(level, log);
      },
    },
  },
});

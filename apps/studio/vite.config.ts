import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const rawBase = process.env.VITE_BASE_PATH || "/redolt/";
const base = rawBase.endsWith("/") ? rawBase : `${rawBase}/`;

export default defineConfig({
  base,
  optimizeDeps: {
    exclude: ["manifold-3d"],
  },
  worker: {
    format: "es",
  },
  resolve: {
    alias: {
      "@engine-three": fileURLToPath(new URL("../../packages/engine_three/src", import.meta.url)),
      three: fileURLToPath(new URL("./node_modules/three", import.meta.url)),
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    target: "es2022",
    rollupOptions: {
      preserveEntrySignatures: "exports-only",
      input: {
        main: fileURLToPath(new URL("./index.html", import.meta.url)),
        bridge: fileURLToPath(new URL("./src/bridge/bridge-actions.ts", import.meta.url)),
      },
      output: {
        entryFileNames: (chunkInfo) =>
          chunkInfo.name === "bridge"
            ? "assets/bridge-actions-bundle.js"
            : "assets/[name]-[hash].js",
        chunkFileNames: "assets/[name]-[hash].js",
      },
    },
  },
});

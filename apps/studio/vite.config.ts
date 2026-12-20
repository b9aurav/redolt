import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const rawBase = process.env.VITE_BASE_PATH || "/redolt/";
const base = rawBase.endsWith("/") ? rawBase : `${rawBase}/`;

export default defineConfig({
  base,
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
  },
});

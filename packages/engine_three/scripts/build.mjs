import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import * as esbuild from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const pkgRoot = path.resolve(__dirname, "..");
const distDir = path.join(pkgRoot, "dist");

fs.mkdirSync(distDir, { recursive: true });

// 1. Build tree-shaken Three.js vendor chunk separately
await esbuild.build({
  entryPoints: [path.join(pkgRoot, "src", "vendor-three.ts")],
  bundle: true,
  minify: true,
  format: "esm",
  target: "es2022",
  outfile: path.join(distDir, "vendor-three.js"),
});

// 2. Build engine_three player runtime separately (budget: < 30 KB gzipped)
const externalizeThreePlugin = {
  name: "externalize-three",
  setup(build) {
    build.onResolve({ filter: /^three(\/.*)?$/ }, () => ({
      path: "./vendor-three.js",
      external: true,
    }));
  },
};

await esbuild.build({
  entryPoints: [path.join(pkgRoot, "src", "main.ts")],
  bundle: true,
  minify: true,
  format: "esm",
  target: "es2022",
  plugins: [externalizeThreePlugin],
  outfile: path.join(distDir, "player.js"),
});

fs.copyFileSync(path.join(pkgRoot, "index.html"), path.join(distDir, "index.html"));

const playerBuf = fs.readFileSync(path.join(distDir, "player.js"));
const vendorBuf = fs.readFileSync(path.join(distDir, "vendor-three.js"));
const playerGz = gzipSync(playerBuf).byteLength;
const vendorGz = gzipSync(vendorBuf).byteLength;

const report = {
  player_raw_bytes: playerBuf.byteLength,
  player_gzip_bytes: playerGz,
  player_budget_bytes: 30 * 1024,
  vendor_three_raw_bytes: vendorBuf.byteLength,
  vendor_three_gzip_bytes: vendorGz,
  total_gzip_bytes: playerGz + vendorGz,
};
fs.writeFileSync(path.join(distDir, "bundle-report.json"), JSON.stringify(report, null, 2) + "\n");

console.log(
  `engine_three built: player=${playerGz} B gzip (${(playerGz / 1024).toFixed(2)} KB, budget 30.00 KB), ` +
    `vendor-three=${(vendorGz / 1024).toFixed(2)} KB gzip, total=${((playerGz + vendorGz) / 1024).toFixed(2)} KB gzip`,
);

if (playerGz >= 30 * 1024) {
  throw new Error(`Player bundle exceeded 30 KB gzip budget: ${playerGz} bytes`);
}

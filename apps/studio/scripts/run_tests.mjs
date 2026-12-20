import { build } from "esbuild";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const studioDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const outDir = mkdtempSync(path.join(tmpdir(), "redolt-studio-test-"));

try {
  const outfile = path.join(outDir, "guardrails.test.mjs");
  await build({
    entryPoints: [path.join(studioDir, "tests", "guardrails.test.ts")],
    bundle: true,
    platform: "node",
    format: "esm",
    outfile,
    sourcemap: "inline",
  });

  const res = spawnSync(process.execPath, ["--test", outfile], {
    stdio: "inherit",
  });
  process.exitCode = res.status ?? 1;
} finally {
  rmSync(outDir, { recursive: true, force: true });
}

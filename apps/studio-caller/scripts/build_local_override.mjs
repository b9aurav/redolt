#!/usr/bin/env node
/**
 * Generate a local-dev copy of apps/studio-caller/ in apps/studio-caller/.local-dev/
 * targeting a local Redolt Studio build (default: http://127.0.0.1:8081/redolt/redolt_studio)
 * so cross-origin tests can run against local apps/studio/dist/ without altering
 * committed production manifests.
 */
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const callerRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const outRoot = path.join(callerRoot, ".local-dev");
const partnerUrl =
  process.argv[2] ||
  process.env.REDOLT_LOCAL_PARTNER_URL ||
  "http://127.0.0.1:8081/redolt/redolt_studio";
const partnerFolder = partnerUrl.replace(/\/[^/]+$/, "/");
const partnerOrigin = new URL(partnerUrl).origin;
const agenticWebDir = path.resolve(callerRoot, "../../../agentic-web");
const buildScript = path.join(
  agenticWebDir,
  "skills/agentify-website/scripts/build_network.mjs",
);

rmSync(outRoot, { recursive: true, force: true });
mkdirSync(outRoot, { recursive: true });
cpSync(path.join(callerRoot, "public"), path.join(outRoot, "public"), { recursive: true });
cpSync(path.join(callerRoot, "agent"), path.join(outRoot, "agent"), { recursive: true });

const hoconPath = path.join(outRoot, "agent/scene_brief_caller.hocon");
const manifestPath = path.join(outRoot, "public/agent-manifest.json");
const networkOutPath = path.join(outRoot, "public/scene_brief_caller.network.json");
const indexPath = path.join(outRoot, "public/index.html");

const hoconText = readFileSync(hoconPath, "utf8").replaceAll(
  "https://b9aurav.github.io/redolt/redolt_studio",
  partnerUrl,
);
writeFileSync(hoconPath, hoconText, "utf8");

const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
manifest.allowed_peers = [partnerOrigin];
writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");

if (existsSync(indexPath)) {
  const indexText = readFileSync(indexPath, "utf8").replaceAll(
    "https://b9aurav.github.io/redolt/",
    partnerFolder,
  );
  writeFileSync(indexPath, indexText, "utf8");
}

const build = spawnSync(
  process.execPath,
  [
    buildScript,
    hoconPath,
    "--manifest",
    manifestPath,
    "--runtime",
    path.join(outRoot, "public/runtime"),
    "--out",
    networkOutPath,
  ],
  { stdio: "inherit" },
);

process.exitCode = build.status ?? 1;

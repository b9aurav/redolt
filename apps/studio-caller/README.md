# Scene Brief Caller (`apps/studio-caller/`)

Minimal cross-origin Open Agentic Website that calls Redolt Studio (`https://b9aurav.github.io/redolt/redolt_studio`) as a partner network.

## Structure

- `agent/scene_brief_caller.hocon`: Single-agent caller network (`brief_coordinator`) listing `website_get_scene_brief` and partner URL `https://b9aurav.github.io/redolt/redolt_studio`.
- `public/`: Static Open Agentic Website (`index.html`, `styles.css`, `site.js`, `site-actions.js`, `agent-manifest.json`, generated `.network.json`, `.well-known/`, `bridge/`, and pinned unchanged `runtime/`).
- `scripts/build_local_override.mjs`: Generates a gitignored `.local-dev/` copy pointing at a local Redolt Studio build (`http://127.0.0.1:8081/redolt/redolt_studio`) for two-origin testing on one machine.

## Verify & Serve Locally

Rebuild/check network artifacts:

```bash
node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/build_network.mjs" \
  agent/scene_brief_caller.hocon \
  --manifest public/agent-manifest.json \
  --runtime public/runtime \
  --out public/scene_brief_caller.network.json \
  --check
```

Serve on a separate host name (`localhost:8082`) from local Studio (`127.0.0.1:8081`) using `serve_site.mjs` so cookies/storage stay isolated by host:

```bash
node "$AGENTIC_WEB_DIR/skills/agentify-website/scripts/serve_site.mjs" \
  apps/studio-caller/public --port 8082 --open-as localhost
```

// Local read action exposing this external caller page's product-shot brief.

const DEFAULT_BRIEF =
  "Validate and preview a brushed-aluminum audio dial scene on Redolt Studio.";

const DEFAULT_YAML = [
  "# Product-shot brief starter scene (Z-up meters)",
  "import: [models/audio_console.model.yaml, models/audio_dial.model.yaml]",
  "video: {length: 4s, fps: 24, size: 1280x720, quality: low}",
  "scene:",
  "  preset: studio_soft",
  "  background: [0.04, 0.05, 0.07]",
  "objects:",
  "  console_deck:",
  "    model: audio_console",
  "    params: {width: 0.24, depth: 0.16, height: 0.04}",
  "    location: [0, 0, 0]",
  "  hero_dial:",
  "    model: audio_dial",
  "    parent: console_deck",
  "    location: [0, 0, 0.04]",
  "output: out.mp4",
].join("\n");

export function registerActions(actions) {
  actions.register({
    name: "get_scene_brief",
    description:
      "Read this page's active product-shot brief text, starter Redolt YAML, and partner link to Redolt Studio. Read-only and local to this page.",
    effect: "read",
    availability: "local-only",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
    execute: () => {
      const briefInput = document.getElementById("brief-input");
      const partnerLink = document.getElementById("partner-studio-link");
      const starterYamlEl = document.getElementById("starter-yaml");
      return {
        ok: true,
        brief:
          briefInput && "value" in briefInput && briefInput.value.trim()
            ? briefInput.value.trim()
            : DEFAULT_BRIEF,
        starter_yaml:
          starterYamlEl && starterYamlEl.textContent
            ? starterYamlEl.textContent
            : DEFAULT_YAML,
        partner_studio_url:
          partnerLink instanceof HTMLAnchorElement
            ? partnerLink.href
            : "https://b9aurav.github.io/redolt/",
      };
    },
  });
}

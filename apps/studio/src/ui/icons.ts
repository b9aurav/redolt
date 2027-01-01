/**
 * Zero-dependency inline 14x14 SVG icon helpers for Redolt Studio buttons.
 * Uses local inline `<svg>` markup only (zero external icon fonts or CDNs).
 */

function iconSvg(paths: string): string {
  return `<svg class="studio-btn-icon" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
}

export const STUDIO_ICONS = {
  send: iconSvg('<path d="M14 2L7.2 8.8"/><path d="M14 2L9.6 14L7.2 8.8L2 6.4L14 2Z"/>'),
  stop: iconSvg('<rect x="3.5" y="3.5" width="9" height="9" rx="1.5"/>'),
  newChat: iconSvg('<path d="M8 3.2V12.8"/><path d="M3.2 8H12.8"/>'),
  developer: iconSvg('<path d="M5.5 4.5L2 8L5.5 11.5"/><path d="M10.5 4.5L14 8L10.5 11.5"/><path d="M9 3.5L7 12.5"/>'),
  settings: iconSvg(
    '<path d="M3 4.5H13"/><path d="M3 8H13"/><path d="M3 11.5H13"/><circle cx="6" cy="4.5" r="1.4" fill="var(--studio-surface, #121720)"/><circle cx="10.5" cy="8" r="1.4" fill="var(--studio-surface, #121720)"/><circle cx="5.5" cy="11.5" r="1.4" fill="var(--studio-surface, #121720)"/>',
  ),
} as const;

export function applyButtonIconAndLabel(
  el: HTMLElement | null | undefined,
  svgMarkup: string,
  labelText: string,
): void {
  if (!el) return;
  const cleanLabel = labelText.trim();
  const labelSpan = document.createElement("span");
  labelSpan.className = "studio-btn-label";
  labelSpan.textContent = cleanLabel;

  const temp = document.createElement("span");
  temp.innerHTML = svgMarkup;
  const svg = temp.firstElementChild;

  el.replaceChildren(...(svg ? [svg, labelSpan] : [labelSpan]));
}

/**
 * Client-side WebGL viewport recording (MediaRecorder + captureStream)
 * and verified local Blender CLI command builders for Redolt Studio's Export modal.
 */

export const PREVIEW_CAPTURE_FPS = 30;
export const DEFAULT_PREVIEW_DURATION_SEC = 4;
export const MIN_PREVIEW_DURATION_SEC = 0.5;
export const MAX_PREVIEW_DURATION_SEC = 120;

export interface PreviewMimeCandidate {
  mimeType: string;
  extension: "mp4" | "webm";
}

export const PREVIEW_MIME_CANDIDATES: readonly PreviewMimeCandidate[] = [
  { mimeType: "video/mp4;codecs=avc1", extension: "mp4" },
  { mimeType: "video/mp4", extension: "mp4" },
  { mimeType: "video/webm;codecs=vp9", extension: "webm" },
  { mimeType: "video/webm;codecs=vp8", extension: "webm" },
  { mimeType: "video/webm", extension: "webm" },
];

export type VideoCaptureSupportResult =
  | {
      supported: true;
      mimeType: string;
      extension: "mp4" | "webm";
    }
  | {
      supported: false;
      reason: string;
    };

export interface TimelineCaptureSummary {
  hasCompiledScene: boolean;
  sceneName: string;
  durationSec: number;
  hasTimelineDuration: boolean;
  fps: number;
  frameStart: number;
  frameEnd: number;
}

export interface BlenderRenderGuide {
  sceneFile: string;
  prerequisitesSummary: string;
  installCommand: string;
  validateCommand: string;
  renderCommand: string;
  pathFallbackNote: string;
}

export function sanitizeSceneStem(rawName: string): string {
  const base = String(rawName || "")
    .trim()
    .split(/[\\/]/)
    .pop() ?? "";
  const noExt = base.replace(/\.(yaml|yml)$/i, "").replace(/[^A-Za-z0-9._-]/g, "_").replace(/^\.+/, "");
  return noExt || "scene";
}

export function normalizeSceneFilename(rawName: string): string {
  return `${sanitizeSceneStem(rawName)}.yaml`;
}

export function buildPreviewVideoFilename(
  sceneFilenameOrName: string,
  extension: "mp4" | "webm",
): string {
  return `${sanitizeSceneStem(sceneFilenameOrName)}_preview.${extension}`;
}

export function formatPreviewCodecLabel(mimeType: string): string {
  const norm = String(mimeType || "").trim().toLowerCase();
  const base = norm.split(";")[0].trim();
  if (norm.includes("avc1") || base === "video/mp4") {
    return "MP4 (H.264)";
  }
  if (norm.includes("vp9")) {
    return "WebM (VP9)";
  }
  if (norm.includes("vp8")) {
    return "WebM (VP8)";
  }
  if (base === "video/webm") {
    return "WebM";
  }
  if (norm.includes("mp4")) {
    return "MP4";
  }
  if (norm.includes("webm")) {
    return "WebM";
  }
  return mimeType.trim() || "Video";
}

export function selectPreviewVideoMime(
  isTypeSupported?: (mimeType: string) => boolean,
): PreviewMimeCandidate | null {
  if (!isTypeSupported) {
    return { mimeType: "video/webm", extension: "webm" };
  }
  for (const candidate of PREVIEW_MIME_CANDIDATES) {
    try {
      if (isTypeSupported(candidate.mimeType)) {
        return { ...candidate };
      }
    } catch {
      // Continue trying remaining MIME candidates.
    }
  }
  return null;
}

export interface MediaRecorderLike {
  readonly state?: string;
  readonly mimeType?: string;
  ondataavailable: ((event: { data?: Blob | null }) => void) | null;
  onstop: (() => void) | null;
  onerror: ((event: { error?: unknown }) => void) | null;
  start: (timesliceMs?: number) => void;
  stop: () => void;
}

export interface MediaRecorderConstructorLike {
  new (stream: MediaStream, options?: { mimeType?: string; videoBitsPerSecond?: number }): MediaRecorderLike;
  isTypeSupported?: (mimeType: string) => boolean;
}

export interface CapturableCanvasLike {
  captureStream?: (frameRate?: number) => MediaStream;
}

export function checkVideoCaptureSupport(
  canvas: CapturableCanvasLike | null | undefined,
  recorderCtor: MediaRecorderConstructorLike | undefined =
    typeof MediaRecorder !== "undefined"
      ? (MediaRecorder as unknown as MediaRecorderConstructorLike)
      : undefined,
): VideoCaptureSupportResult {
  if (!canvas || typeof canvas.captureStream !== "function") {
    return {
      supported: false,
      reason:
        "Browser video capture is unavailable because HTMLCanvasElement.captureStream() is not supported here. Use Option B to download the YAML bundle and render locally.",
    };
  }
  if (typeof recorderCtor !== "function") {
    return {
      supported: false,
      reason:
        "Browser video capture is unavailable because MediaRecorder is not supported in this browser. Use Option B to download the YAML bundle and render locally.",
    };
  }
  const checker =
    typeof recorderCtor.isTypeSupported === "function"
      ? (mime: string) => Boolean(recorderCtor.isTypeSupported!(mime))
      : undefined;
  const chosen = selectPreviewVideoMime(checker);
  if (!chosen) {
    return {
      supported: false,
      reason:
        "No compatible MP4 or WebM video codec is supported by MediaRecorder in this browser. Use Option B to download the YAML bundle and render locally.",
    };
  }
  return {
    supported: true,
    mimeType: chosen.mimeType,
    extension: chosen.extension,
  };
}

export function resolvePreviewDurationSec(
  timeline: Pick<TimelineCaptureSummary, "frameStart" | "frameEnd" | "fps"> | null | undefined,
): { durationSec: number; hasTimelineDuration: boolean } {
  if (!timeline || timeline.frameEnd <= timeline.frameStart || timeline.fps <= 0) {
    return { durationSec: DEFAULT_PREVIEW_DURATION_SEC, hasTimelineDuration: false };
  }
  const rawSec = (timeline.frameEnd - timeline.frameStart) / timeline.fps;
  if (!Number.isFinite(rawSec) || rawSec <= 0) {
    return { durationSec: DEFAULT_PREVIEW_DURATION_SEC, hasTimelineDuration: false };
  }
  const clamped = Math.min(
    MAX_PREVIEW_DURATION_SEC,
    Math.max(MIN_PREVIEW_DURATION_SEC, Math.round(rawSec * 10) / 10),
  );
  return { durationSec: clamped, hasTimelineDuration: true };
}

export function buildBlenderRenderGuide(sceneFilename: string): BlenderRenderGuide {
  const sceneFile = normalizeSceneFilename(sceneFilename);
  return {
    sceneFile,
    prerequisitesSummary:
      "Requires Python 3.11+ and Blender 5.0+ (tested on 5.2 and 5.3) on PATH or via REDOLT_BLENDER_BIN (packages/engine_blender runs automatically from the cloned repo).",
    installCommand: [
      "git clone https://github.com/b9aurav/redolt.git",
      "cd redolt",
      "pip install -e packages/engine_ir -e packages/engine_geometry -e packages/engine_core",
    ].join("\n"),
    validateCommand: `redolt check ${sceneFile} --verify-geometry`,
    renderCommand: `redolt render ${sceneFile}`,
    pathFallbackNote:
      "Run steps 2 and 3 inside the unzipped bundle folder (or pass the path to the unzipped .yaml). If redolt is not on PATH, use python -m engine_core.cli instead.",
  };
}

export class PreviewRecordingCancelledError extends Error {
  constructor() {
    super("Preview video recording cancelled.");
    this.name = "PreviewRecordingCancelledError";
  }
}

export interface PreviewVideoCaptureController {
  cancel: () => void;
  promise: Promise<{
    blob: Blob;
    mimeType: string;
    extension: "mp4" | "webm";
    filename: string;
    durationSec: number;
  }>;
}

export interface StartPreviewCaptureOptions {
  canvas: CapturableCanvasLike;
  sceneName: string;
  durationSec: number;
  fps?: number;
  recorderCtor?: MediaRecorderConstructorLike;
  onProgress?: (elapsedSec: number, totalSec: number) => void;
  now?: () => number;
}

/**
 * Start a timed MediaRecorder capture off a Three.js WebGL canvas.
 * Callers are responsible for preparing/resetting timeline playback before
 * invoking and restoring playback state in a finally/catch handler.
 */
export function startCanvasPreviewCapture(
  opts: StartPreviewCaptureOptions,
): PreviewVideoCaptureController {
  const fps = opts.fps ?? PREVIEW_CAPTURE_FPS;
  const durationSec = Math.max(MIN_PREVIEW_DURATION_SEC, opts.durationSec || DEFAULT_PREVIEW_DURATION_SEC);
  const durationMs = Math.round(durationSec * 1000);
  const recorderCtor =
    opts.recorderCtor ??
    (typeof MediaRecorder !== "undefined"
      ? (MediaRecorder as unknown as MediaRecorderConstructorLike)
      : undefined);

  const support = checkVideoCaptureSupport(opts.canvas, recorderCtor);
  if (!support.supported) {
    return {
      cancel: () => {},
      promise: Promise.reject(new Error(support.reason)),
    };
  }

  let cancelled = false;
  let settled = false;
  let progressTimer: ReturnType<typeof setInterval> | null = null;
  let stopTimer: ReturnType<typeof setTimeout> | null = null;
  let stream: MediaStream | null = null;
  let recorder: MediaRecorderLike | null = null;
  const nowFn = opts.now ?? (() => performance.now());

  const stopTracks = () => {
    if (stream && typeof stream.getTracks === "function") {
      for (const track of stream.getTracks()) {
        try {
          track.stop();
        } catch {
          // Ignore track shutdown failures.
        }
      }
    }
  };

  const clearTimers = () => {
    if (progressTimer !== null) {
      clearInterval(progressTimer);
      progressTimer = null;
    }
    if (stopTimer !== null) {
      clearTimeout(stopTimer);
      stopTimer = null;
    }
  };

  let rejectOuter!: (err: Error) => void;

  const promise = new Promise<{
    blob: Blob;
    mimeType: string;
    extension: "mp4" | "webm";
    filename: string;
    durationSec: number;
  }>((resolve, reject) => {
    rejectOuter = reject;
    try {
      stream = opts.canvas.captureStream!(fps);
      const Ctor = recorderCtor!;
      try {
        recorder = new Ctor(stream, {
          mimeType: support.mimeType,
          videoBitsPerSecond: 6_000_000,
        });
      } catch {
        recorder = new Ctor(stream);
      }

      const chunks: Blob[] = [];
      const resolvedMime = recorder.mimeType || support.mimeType;
      const ext: "mp4" | "webm" = resolvedMime.includes("mp4") ? "mp4" : "webm";

      recorder.ondataavailable = (ev) => {
        if (cancelled) return;
        if (ev?.data && ev.data.size > 0) {
          chunks.push(ev.data);
        }
      };

      recorder.onerror = (ev) => {
        if (settled) return;
        settled = true;
        clearTimers();
        stopTracks();
        if (cancelled) {
          reject(new PreviewRecordingCancelledError());
          return;
        }
        const detail = ev?.error instanceof Error ? ev.error.message : String(ev?.error || "Recorder error");
        reject(new Error(`Preview recording failed: ${detail}`));
      };

      recorder.onstop = () => {
        if (settled) return;
        settled = true;
        clearTimers();
        stopTracks();
        if (cancelled) {
          reject(new PreviewRecordingCancelledError());
          return;
        }
        if (chunks.length === 0) {
          reject(new Error("Recorded video stream produced 0 bytes."));
          return;
        }
        const blob = new Blob(chunks, { type: resolvedMime });
        resolve({
          blob,
          mimeType: resolvedMime,
          extension: ext,
          filename: buildPreviewVideoFilename(opts.sceneName, ext),
          durationSec,
        });
      };

      const startTime = nowFn();
      opts.onProgress?.(0, durationSec);
      recorder.start(200);

      progressTimer = setInterval(() => {
        if (cancelled || settled) return;
        const elapsedSec = Math.min(durationSec, Math.max(0, (nowFn() - startTime) / 1000));
        opts.onProgress?.(elapsedSec, durationSec);
      }, 100);

      stopTimer = setTimeout(() => {
        if (cancelled || settled || !recorder) return;
        opts.onProgress?.(durationSec, durationSec);
        try {
          if (recorder.state !== "inactive") {
            recorder.stop();
          }
        } catch (err) {
          if (!settled) {
            settled = true;
            clearTimers();
            stopTracks();
            reject(err instanceof Error ? err : new Error(String(err)));
          }
        }
      }, durationMs);
    } catch (err) {
      settled = true;
      clearTimers();
      stopTracks();
      reject(err instanceof Error ? err : new Error(String(err)));
    }
  });

  return {
    cancel: () => {
      if (cancelled || settled) return;
      cancelled = true;
      clearTimers();
      try {
        if (recorder && recorder.state !== "inactive") {
          recorder.stop();
        } else if (!settled) {
          settled = true;
          stopTracks();
          rejectOuter(new PreviewRecordingCancelledError());
        }
      } catch {
        if (!settled) {
          settled = true;
          stopTracks();
          rejectOuter(new PreviewRecordingCancelledError());
        }
      }
    },
    promise,
  };
}

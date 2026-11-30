/**
 * Stable AI asset storage.
 *
 * Generated assets are written as independent files under the user's
 * `ai-assets/` directory and referenced by `/ai-assets/<session>/<asset>.<ext>`.
 * The vizzy protocol serves that prefix from the same root, so a project keeps
 * rendering after an app restart (unlike a session `camxora-media://` token).
 *
 * Pure Node: callers pass the managed root, which keeps this testable without
 * Electron.
 */
import fs from "node:fs";
import path from "node:path";

export const AI_ASSET_URL_PREFIX = "/ai-assets";

const IMAGE_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"]);
const VIDEO_EXTENSIONS = new Set([".mp4", ".webm"]);
const ALL_EXTENSIONS = new Set([...IMAGE_EXTENSIONS, ...VIDEO_EXTENSIONS]);

export interface WrittenAiAsset {
  /** Relative URL to store in a MediaAsset. */
  url: string;
  filePath: string;
  bytes: number;
}

function safeSegment(value: string, label: string): string {
  const trimmed = value.trim();
  if (
    trimmed.length === 0 ||
    trimmed === "." ||
    trimmed === ".." ||
    !/^[A-Za-z0-9._-]+$/.test(trimmed)
  ) {
    throw new Error(`Invalid ${label} for an AI asset path.`);
  }
  return trimmed;
}

export function normaliseAiAssetExtension(extension: string): string {
  const normalised = extension.startsWith(".")
    ? extension.toLowerCase()
    : `.${extension.toLowerCase()}`;
  if (!ALL_EXTENSIONS.has(normalised)) {
    throw new Error(`Unsupported AI asset extension: ${extension}`);
  }
  return normalised;
}

export function extensionForMime(mime: string): string {
  const base = mime.split(";", 1)[0].trim().toLowerCase();
  if (base === "image/png") return ".png";
  if (base === "image/jpeg" || base === "image/jpg") return ".jpg";
  if (base === "image/webp") return ".webp";
  if (base === "image/gif") return ".gif";
  if (base === "image/svg+xml") return ".svg";
  if (base === "video/mp4") return ".mp4";
  if (base === "video/webm") return ".webm";
  return ".png";
}

function isInside(root: string, target: string): boolean {
  const relative = path.relative(root, target);
  return relative !== "" && !relative.startsWith("..") && !path.isAbsolute(relative);
}

/**
 * Write one generated asset atomically. Returns the stable project URL.
 */
export function writeAiAssetToRoot(
  root: string,
  sessionId: string,
  assetId: string,
  extension: string,
  bytes: Uint8Array,
): WrittenAiAsset {
  const resolvedRoot = path.resolve(root);
  const session = safeSegment(sessionId, "session id");
  const asset = safeSegment(assetId, "asset id");
  const ext = normaliseAiAssetExtension(extension);
  const directory = path.join(resolvedRoot, session);
  const filePath = path.join(directory, `${asset}${ext}`);
  if (!isInside(resolvedRoot, filePath)) {
    throw new Error("AI asset path escapes the managed root.");
  }
  fs.mkdirSync(directory, { recursive: true });
  const temp = path.join(
    directory,
    `.${asset}.${process.pid}-${Date.now().toString(36)}.tmp`,
  );
  try {
    fs.writeFileSync(temp, bytes, { flag: "wx" });
  } catch (error) {
    try {
      fs.unlinkSync(temp);
    } catch {
      // Nothing to clean up.
    }
    throw error;
  }
  fs.renameSync(temp, filePath);
  return {
    url: `${AI_ASSET_URL_PREFIX}/${session}/${asset}${ext}`,
    filePath,
    bytes: bytes.byteLength,
  };
}

export function isAiAssetUrl(value: string): boolean {
  return value === AI_ASSET_URL_PREFIX || value.startsWith(`${AI_ASSET_URL_PREFIX}/`);
}

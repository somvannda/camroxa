import fs from "node:fs";
import path from "node:path";

export interface ImageCacheMeta {
  jobId: string;
  updatedAt: string;
}

export function imageCacheMetaPath(target: string): string {
  return `${target}.camxora-meta.json`;
}

export function readImageCacheMeta(target: string): ImageCacheMeta | null {
  try {
    const raw = fs.readFileSync(imageCacheMetaPath(target), "utf8");
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const jobId = typeof parsed.jobId === "string" ? parsed.jobId : "";
    const updatedAt = typeof parsed.updatedAt === "string" ? parsed.updatedAt : "";
    if (!jobId || !updatedAt) return null;
    return { jobId, updatedAt };
  } catch {
    return null;
  }
}

export function writeImageCacheMeta(target: string, meta: ImageCacheMeta): void {
  if (!meta.jobId || !meta.updatedAt) return;
  try {
    fs.writeFileSync(imageCacheMetaPath(target), JSON.stringify(meta));
  } catch {
    // Metadata only improves freshness checks; the cached image still works.
  }
}

export function writeCachedImage(
  target: string,
  bytes: Uint8Array | Buffer,
  meta: ImageCacheMeta,
): void {
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, bytes);
  writeImageCacheMeta(target, meta);
}

export function cachedImageMatches(
  target: string,
  jobId: string,
  updatedAt: string,
): boolean {
  if (!jobId || !updatedAt) return false;
  try {
    const stat = fs.statSync(target);
    if (!stat.isFile() || stat.size <= 0) return false;
  } catch {
    return false;
  }
  const meta = readImageCacheMeta(target);
  return Boolean(meta && meta.jobId === jobId && meta.updatedAt === updatedAt);
}

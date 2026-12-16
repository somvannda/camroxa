import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  cachedImageMatches,
  readImageCacheMeta,
  writeCachedImage,
} from "../../electron/services/image-cache";

const roots: string[] = [];

function tempRoot(): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-image-cache-"));
  roots.push(root);
  return root;
}

afterEach(() => {
  for (const root of roots.splice(0)) {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

describe("image cache", () => {
  it("invalidates a cached image when the job timestamp changes", () => {
    const target = path.join(tempRoot(), "run", "background-16x9.png");
    writeCachedImage(target, Buffer.from("old-image"), {
      jobId: "job-bg",
      updatedAt: "2026-12-16T06:10:00Z",
    });

    expect(cachedImageMatches(target, "job-bg", "2026-12-16T06:10:00Z")).toBe(true);
    expect(cachedImageMatches(target, "job-bg", "2026-12-16T11:24:00Z")).toBe(false);
    expect(cachedImageMatches(target, "other-job", "2026-12-16T06:10:00Z")).toBe(false);
    expect(readImageCacheMeta(target)).toEqual({
      jobId: "job-bg",
      updatedAt: "2026-12-16T06:10:00Z",
    });

    writeCachedImage(target, Buffer.from("new-image"), {
      jobId: "job-bg",
      updatedAt: "2026-12-16T11:24:00Z",
    });
    expect(fs.readFileSync(target, "utf8")).toBe("new-image");
    expect(cachedImageMatches(target, "job-bg", "2026-12-16T11:24:00Z")).toBe(true);
  });

  it("treats a legacy cached file without metadata as stale", () => {
    const target = path.join(tempRoot(), "background-16x9.png");
    fs.writeFileSync(target, "legacy-image");
    expect(cachedImageMatches(target, "job-bg", "2026-12-16T11:24:00Z")).toBe(false);
  });
});

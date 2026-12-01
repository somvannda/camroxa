import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import {
  extensionForMime,
  isAiAssetUrl,
  normaliseAiAssetExtension,
  writeAiAssetToRoot,
} from "../../electron/services/ai-assets";

let root: string;

beforeAll(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-ai-assets-"));
});

afterAll(() => {
  fs.rmSync(root, { recursive: true, force: true });
});

describe("stable AI asset storage", () => {
  it("writes an independent file and returns a stable URL", () => {
    const bytes = new Uint8Array([137, 80, 78, 71]);
    const written = writeAiAssetToRoot(root, "session-1", "asset-1", "png", bytes);
    expect(written.url).toBe("/ai-assets/session-1/asset-1.png");
    expect(fs.readFileSync(written.filePath)).toEqual(Buffer.from(bytes));
    expect(written.bytes).toBe(4);
    expect(isAiAssetUrl(written.url)).toBe(true);
  });

  it("normalises and rejects extensions", () => {
    expect(normaliseAiAssetExtension(".WEBP")).toBe(".webp");
    expect(() => normaliseAiAssetExtension("exe")).toThrow(/Unsupported/);
  });

  it("maps provider content types to supported extensions", () => {
    expect(extensionForMime("image/png")).toBe(".png");
    expect(extensionForMime("image/jpeg; charset=binary")).toBe(".jpg");
    expect(extensionForMime("image/webp")).toBe(".webp");
    expect(extensionForMime("application/octet-stream")).toBe(".png");
  });

  it("rejects path traversal in session or asset ids", () => {
    expect(() =>
      writeAiAssetToRoot(root, "../escape", "asset", "png", new Uint8Array()),
    ).toThrow(/Invalid session id/);
    expect(() =>
      writeAiAssetToRoot(root, "session", "..", "png", new Uint8Array()),
    ).toThrow(/Invalid asset id/);
  });

  it("recognises only the managed URL prefix", () => {
    expect(isAiAssetUrl("/ai-assets/session/a.png")).toBe(true);
    expect(isAiAssetUrl("/media/a.png")).toBe(false);
    expect(isAiAssetUrl("camxora-media://local/x")).toBe(false);
  });
});

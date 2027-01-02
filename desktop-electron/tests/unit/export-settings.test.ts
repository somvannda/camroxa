import { describe, expect, it } from "vitest";
import { defaultExportBitrate } from "../../electron/shared/export-bitrate";
import { defaultExportFps } from "../../src/features/vizzy/export-settings";

describe("export defaults", () => {
  it("stays near the YouTube upload guideline", () => {
    expect(defaultExportBitrate(854, 480)).toBe(5);
    expect(defaultExportBitrate(1280, 720)).toBe(8);
    expect(defaultExportBitrate(1920, 1080)).toBe(12);
    expect(defaultExportBitrate(2560, 1440)).toBe(20);
    expect(defaultExportBitrate(3840, 2160)).toBe(40);
  });

  it("treats a reel by its short side", () => {
    expect(defaultExportBitrate(1080, 1920)).toBe(12);
    expect(defaultExportBitrate(1440, 2560)).toBe(20);
  });

  it("keeps 30 fps as the default", () => {
    expect(defaultExportFps(undefined)).toBe(30);
    expect(defaultExportFps(24)).toBe(24);
    expect(defaultExportFps(60)).toBe(60);
  });
});

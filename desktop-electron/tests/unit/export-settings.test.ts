import { describe, expect, it } from "vitest";
import {
  defaultExportBitrate,
  defaultExportFps,
} from "../../src/features/vizzy/export-settings";

describe("export defaults", () => {
  it("caps 1080p at 12 Mbps so the encoder keeps up with 30 fps", () => {
    expect(defaultExportBitrate(1080)).toBe(12);
    expect(defaultExportBitrate(720)).toBe(8);
    expect(defaultExportBitrate(480)).toBe(5);
    expect(defaultExportBitrate(2160)).toBe(75);
  });

  it("keeps 30 fps as the default", () => {
    expect(defaultExportFps(undefined)).toBe(30);
    expect(defaultExportFps(24)).toBe(24);
    expect(defaultExportFps(60)).toBe(60);
  });
});

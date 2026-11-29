import { describe, expect, it } from "vitest";
import { hasUpdate, installLabel } from "../../src/features/marketplace/marketplace-model";

describe("marketplace updates", () => {
  it("flags a newer catalog version", () => {
    expect(hasUpdate({ marketplaceVersion: "1.0" }, "1.1")).toBe(true);
  });

  it("does not flag the same version", () => {
    expect(hasUpdate({ marketplaceVersion: "1.0" }, "1.0")).toBe(false);
  });

  it("ignores local templates and missing versions", () => {
    expect(hasUpdate(undefined, "1.1")).toBe(false);
    expect(hasUpdate({ marketplaceVersion: null }, "1.1")).toBe(false);
    expect(hasUpdate({ marketplaceVersion: "1.0" }, undefined)).toBe(false);
  });

  it("labels the action", () => {
    expect(installLabel(false, false)).toBe("Install");
    expect(installLabel(true, false)).toBe("Reinstall");
    expect(installLabel(true, false, true)).toBe("Update");
    expect(installLabel(true, true, true)).toBe("Installing…");
  });
});

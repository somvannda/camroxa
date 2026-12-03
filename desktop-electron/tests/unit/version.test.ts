import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { APP_VERSION } from "../../electron/shared/version";

/**
 * `package.json` drives electron-builder and electron-updater, while
 * `APP_VERSION` drives logs, the About panel and the update feed request.
 * They drifted in 2.1.0, which made the app report 2.0.6 while running the
 * 2.1.0 build. Keep them in lockstep.
 */
describe("APP_VERSION", () => {
  it("matches desktop-electron/package.json", () => {
    const packagePath = fileURLToPath(new URL("../../package.json", import.meta.url));
    const pkg = JSON.parse(readFileSync(packagePath, "utf8")) as { version?: string };

    expect(APP_VERSION).toBe(pkg.version);
  });
});

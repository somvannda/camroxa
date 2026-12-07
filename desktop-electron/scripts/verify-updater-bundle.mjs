/**
 * Guard the packaged updater runtime.
 *
 * electron-updater is a production dependency, but npm may nest its fs-extra
 * under node_modules/electron-updater. electron-builder only hoists some of
 * those, which shipped 2.0.9 with a working app and a dead updater
 * ("Cannot find module 'graceful-fs'"). Fail the build instead.
 */
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";

const require = createRequire(import.meta.url);
const { listPackage } = require("@electron/asar");

const asarPath = path.join(
  process.cwd(),
  "release",
  "win-unpacked",
  "resources",
  "app.asar",
);

if (!fs.existsSync(asarPath)) {
  console.error(`verify-updater-bundle: missing asar at ${asarPath}`);
  process.exit(1);
}

const entries = new Set(
  listPackage(asarPath).map((entry) =>
    entry.replace(/\\/g, "/").replace(/^\/+/, ""),
  ),
);

const required = [
  "node_modules/electron-updater/out/main.js",
  "node_modules/fs-extra/package.json",
  "node_modules/graceful-fs/package.json",
  "node_modules/js-yaml/package.json",
  "node_modules/builder-util-runtime/package.json",
];

const missing = required.filter((entry) => !entries.has(entry));
if (missing.length) {
  console.error(
    `verify-updater-bundle: missing from app.asar:\n  ${missing.join("\n  ")}`,
  );
  process.exit(1);
}

console.log("verify-updater-bundle: OK");

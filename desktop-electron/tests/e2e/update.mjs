import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { _electron as electron } from "playwright";

const root = process.cwd();
const artifacts = path.join(root, "artifacts");
const userData = path.join(artifacts, "e2e-update");
const autoUserData = path.join(artifacts, "e2e-update-auto");
fs.mkdirSync(artifacts, { recursive: true });
fs.rmSync(userData, { recursive: true, force: true });
fs.rmSync(autoUserData, { recursive: true, force: true });

// A generic-provider feed: electron-updater verifies this sha512 before it
// reports the update as ready. The bytes are never executed by this spec.
const installerBytes = Buffer.from("camxora-e2e-installer");
const installerSha512 = crypto.createHash("sha512").update(installerBytes).digest("base64");
// A dev Electron run reports Electron's own version (45.x) to electron-updater,
// so the fixture must be newer than that; packaged builds see the app version.
const updateVersion = "99.0.0";

const server = http.createServer((request, response) => {
  const pathname = new URL(request.url ?? "/", "http://127.0.0.1").pathname;
  if (pathname === "/latest.yml") {
    const body = [
      `version: ${updateVersion}`,
      "files:",
      `  - url: Camxora-${updateVersion}-setup.exe`,
      `    sha512: ${installerSha512}`,
      `    size: ${installerBytes.length}`,
      `path: Camxora-${updateVersion}-setup.exe`,
      `sha512: ${installerSha512}`,
      "releaseDate: '2026-11-30T00:00:00Z'",
      "",
    ].join("\n");
    response.writeHead(200, {
      "content-type": "text/yaml",
      "content-length": Buffer.byteLength(body),
    });
    response.end(body);
    return;
  }
  if (pathname === `/Camxora-${updateVersion}-setup.exe`) {
    response.writeHead(200, {
      "content-type": "application/octet-stream",
      "content-length": installerBytes.length,
    });
    response.end(installerBytes);
    return;
  }
  if (pathname !== "/release.json") {
    response.writeHead(404).end();
    return;
  }
  const body = JSON.stringify({
    version: updateVersion,
    mandatory: true,
    notes: "Security update for the desktop client.",
    url: `https://example.com/camxora-${updateVersion}.exe`,
  });
  response.writeHead(200, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(body),
  });
  response.end(body);
});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = server.address().port;

function launch(extraEnv) {
  return electron.launch({
    args: ["dist-electron/main.cjs"],
    cwd: root,
    env: {
      ...process.env,
      CAMXORA_DEV_AUTH: "1",
      CAMXORA_USER_DATA_DIR: userData,
      ...extraEnv,
    },
  });
}

async function expectGate(extraEnv, label) {
  const app = await launch(extraEnv);
  try {
    const window = await app.firstWindow();
    await window.waitForLoadState("domcontentloaded");
    await window.getByRole("heading", { name: "Update required" }).waitFor({ timeout: 10_000 });
    const text = await window.locator("body").innerText();
    if (!text.includes(updateVersion) || !text.includes("Security update")) {
      throw new Error(`${label}: mandatory gate did not render the stored offer`);
    }
    return true;
  } finally {
    await app.close();
  }
}

try {
  // 1. A mandatory offer blocks the app and is persisted.
  const first = await launch({
    CAMXORA_UPDATE_MANIFEST_URL: `http://127.0.0.1:${port}/release.json`,
    CAMXORA_UPDATE_ALLOW_HTTP: "1",
  });
  try {
    const window = await first.firstWindow();
    await window.waitForLoadState("domcontentloaded");
    await window.getByRole("heading", { name: "Update required" }).waitFor({ timeout: 10_000 });
    const text = await window.locator("body").innerText();
    await window.screenshot({ path: path.join(artifacts, "update-required.png"), fullPage: true });
    console.log(
      JSON.stringify({
        mandatoryUpdate: true,
        hasVersion: text.includes(updateVersion),
        hasNotes: text.includes("Security update"),
      }),
    );
    if (!text.includes(updateVersion) || !text.includes("Security update")) {
      throw new Error("Mandatory update gate did not render the manifest");
    }
  } finally {
    await first.close();
  }

  // 2. The stored gate survives an unreachable update service.
  await expectGate(
    { CAMXORA_API_BASE_URL: "http://127.0.0.1:59998/api/v1" },
    "offline persistence",
  );
  console.log(JSON.stringify({ persistedOffline: true }));

  // 3. A confirmed 404 withdraws the offer and clears the stored gate.
  const withdrawn = await launch({
    CAMXORA_API_BASE_URL: `http://127.0.0.1:${port}/api/v1`,
  });
  try {
    const window = await withdrawn.firstWindow();
    await window.waitForLoadState("domcontentloaded");
    await window.getByRole("heading", { name: "Dashboard" }).waitFor({ timeout: 10_000 });
    const gate = await window.getByRole("heading", { name: "Update required" }).count();
    if (gate !== 0) throw new Error("A withdrawn update must not block the app");
    console.log(JSON.stringify({ withdrawnCleared: true }));
  } finally {
    await withdrawn.close();
  }

  // 4. The background updater downloads the feed, verifies the sha512 and
  //    waits for the user's click in the title bar (never auto-restarts).
  // electron-updater resolves the dev config next to the launched entry point.
  const devConfig = path.join(root, "dist-electron", "dev-app-update.yml");
  const cacheDir = `camxora-updater-e2e-${Date.now()}`;
  fs.writeFileSync(
    devConfig,
    `provider: generic\nurl: http://127.0.0.1:${port}\nupdaterCacheDirName: ${cacheDir}\n`,
  );
  const auto = await electron.launch({
    args: ["dist-electron/main.cjs"],
    cwd: root,
    env: {
      ...process.env,
      CAMXORA_DEV_AUTH: "1",
      CAMXORA_E2E: "1",
      CAMXORA_USER_DATA_DIR: autoUserData,
      CAMXORA_UPDATER: "1",
      CAMXORA_UPDATE_FEED_URL: `http://127.0.0.1:${port}`,
      CAMXORA_UPDATE_ALLOW_HTTP: "1",
      CAMXORA_UPDATER_INITIAL_DELAY_MS: "300",
      CAMXORA_API_BASE_URL: `http://127.0.0.1:${port}/api/v1`,
    },
  });
  try {
    const window = await auto.firstWindow();
    await window.waitForLoadState("domcontentloaded");
    await window.getByRole("heading", { name: "Dashboard" }).waitFor({ timeout: 15_000 });
    // Deterministic kick; the background schedule uses the same check().
    await window.evaluate(async () => window.camxora.updates.retry());
    await window.waitForFunction(
      async () => {
        const bridge = window.camxora?.updates;
        if (!bridge) return false;
        const result = await bridge.state();
        return Boolean(result.ok && result.data?.phase === "ready");
      },
      undefined,
      { timeout: 60_000 },
    );
    const state = await window.evaluate(async () => {
      const result = await window.camxora.updates.state();
      return result.ok ? result.data : null;
    });
    if (!state || state.phase !== "ready" || state.version !== updateVersion) {
      throw new Error(`Updater did not reach ready: ${JSON.stringify(state)}`);
    }
    const button = window.locator('[data-testid="update-button"]');
    await button.waitFor({ timeout: 10_000 });
    await button.click();
    await window
      .getByText(`Camxora ${updateVersion} is ready`, { exact: false })
      .waitFor({ timeout: 10_000 });
    await window.locator('[data-testid="update-install"]').waitFor({ timeout: 5_000 });
    console.log(
      JSON.stringify({
        autoUpdateReady: true,
        version: state.version,
        percent: state.percent,
      }),
    );
  } finally {
    await auto.close();
    fs.rmSync(devConfig, { force: true });
    fs.rmSync(path.join(process.env.LOCALAPPDATA ?? "", cacheDir), {
      recursive: true,
      force: true,
    });
  }
} finally {
  server.close();
}

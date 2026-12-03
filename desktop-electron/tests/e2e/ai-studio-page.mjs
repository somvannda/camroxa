/**
 * Top-level AI Studio route regression test.
 *
 * Boots the packaged Electron main with dev auth, opens the "AI Studio" sidebar
 * page, proves the hosted editor switched to its full-page workspace with the
 * live preview, then clicks Back to editor and proves the shell returns to
 * /vizzy and restores the normal editor layout.
 *
 * Requires `npm run build` and `npm run vizzy:build` first.
 */
import fs from "node:fs";
import path from "node:path";
import { _electron as electron } from "playwright";

const root = process.cwd();
const artifacts = path.join(root, "artifacts", "ai-studio-page");
const userData = path.join(artifacts, "user-data");
fs.mkdirSync(artifacts, { recursive: true });
fs.rmSync(userData, { recursive: true, force: true });

function fail(message) {
  throw new Error(message);
}

async function poll(fn, label, timeoutMs = 60_000, intervalMs = 300) {
  const deadline = Date.now() + timeoutMs;
  let last;
  while (Date.now() < deadline) {
    last = await fn();
    if (last) return last;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  fail(`Timed out waiting for ${label} (last: ${JSON.stringify(last)})`);
}

const app = await electron.launch({
  args: ["dist-electron/main.cjs"],
  cwd: root,
  env: {
    ...process.env,
    CAMXORA_DEV_AUTH: "1",
    CAMXORA_E2E: "1",
    CAMXORA_USER_DATA_DIR: userData,
    CAMXORA_API_BASE_URL: process.env.CAMXORA_API_BASE_URL ?? "http://127.0.0.1:8000/api/v1",
  },
});

/** Run a script inside the hosted editor's webContents. */
function inView(script) {
  return app.evaluate(async ({ webContents }, source) => {
    const target = webContents
      .getAllWebContents()
      .find((contents) => contents.getURL().startsWith("camxora-vizzy://"));
    if (!target) return null;
    return target.executeJavaScript(source, true);
  }, script);
}

try {
  const window = await app.firstWindow();
  await window.waitForLoadState("domcontentloaded");

  await window.getByRole("link", { name: "AI Studio" }).click();
  await window.getByTestId("ai-studio-view-slot").waitFor({ timeout: 15_000 });

  const state = await poll(
    async () => {
      const result = await window.evaluate(() => window.camxora.vizzy.state());
      return result?.ok && result.data.attached && result.data.ready ? result.data : null;
    },
    "the hosted editor to report ready",
  );
  if (!state.attached) fail("vizzy:state does not report an attached view");

  const workspace = await poll(
    () =>
      inView(`(() => {
        const page = document.querySelector("#ai-studio-page");
        const panel = document.querySelector("#ai-panel");
        const stage = document.querySelector("#stage-wrap");
        const timeline = document.querySelector("#timeline-wrap");
        if (!page || page.hidden || !panel || panel.dataset.layout !== "page") return null;
        if (!stage || stage.parentElement?.id !== "ai-page-stage") return null;
        if (!timeline || timeline.parentElement?.id !== "ai-page-timeline") return null;
        const box = (node) => {
          const rect = node.getBoundingClientRect();
          return { width: Math.round(rect.width), height: Math.round(rect.height) };
        };
        return {
          panel: box(panel),
          stage: box(stage),
          timeline: box(timeline),
          composer: box(panel.querySelector(".ai-composer")),
          play: Boolean(document.querySelector("#btn-play")),
          audio: Boolean(document.querySelector("#btn-audio")),
          rail: Boolean(document.querySelector("#rail-ai-studio")),
        };
      })()`),
    "the AI Studio workspace to open inside the editor",
  );

  if (!workspace.rail) fail("the Vizzy rail lost its AI Studio entry");
  if (!workspace.play || !workspace.audio) {
    fail("the AI Studio page is missing transport or audio controls");
  }
  if (workspace.timeline.width < 600 || workspace.timeline.height < 100) {
    fail(`timeline did not fill the page: ${JSON.stringify(workspace.timeline)}`);
  }
  if (workspace.panel.width < 600) {
    fail(`AI Studio panel is still narrow: ${JSON.stringify(workspace.panel)}`);
  }
  if (workspace.stage.width < 300 || workspace.stage.height < 200) {
    fail(`live preview did not fill the workspace: ${JSON.stringify(workspace.stage)}`);
  }
  if (workspace.composer.width < 280) {
    fail(`prompt composer is too narrow: ${JSON.stringify(workspace.composer)}`);
  }

  // Back to editor should notify the shell, which routes to the Vizzy page.
  await inView('document.querySelector("#ai-page-close")?.click(); true');
  await poll(
    () => window.evaluate(() => window.location.hash.includes("/vizzy")),
    "the shell to navigate back to /vizzy",
  );

  const restored = await poll(
    () =>
      inView(`(() => {
        const page = document.querySelector("#ai-studio-page");
        const panel = document.querySelector("#ai-panel");
        const stage = document.querySelector("#stage-wrap");
        const timeline = document.querySelector("#timeline-wrap");
        if (!page || !page.hidden) return null;
        if (!panel || panel.dataset.layout) return null;
        if (!stage || stage.parentElement?.id !== "app") return null;
        if (!timeline || timeline.parentElement?.id !== "app") return null;
        return { restored: true };
      })()`),
    "the editor layout to be restored",
  );

  console.log(
    JSON.stringify({
      ok: true,
      route: "/ai-studio",
      workspace,
      restored,
    }),
  );
} finally {
  await app.close();
}

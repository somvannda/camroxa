/**
 * AI Studio UI regression test.
 *
 * Loads the built editor (`vizzy-dist`) in Chromium with a fake host bridge so
 * layout, transcript, progress, undo and cancel can be tested without the
 * backend. Requires `npm run vizzy:build`.
 */
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const root = process.cwd();
const dist = path.join(root, "vizzy-dist");
if (!fs.existsSync(path.join(dist, "index.html"))) {
  throw new Error("vizzy-dist/index.html is missing; run `npm run vizzy:build` first.");
}

const PNG_BYTES = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nXQAAAAASUVORK5CYII=",
  "base64",
);
const aiAssetsRoot = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-ai-ui-assets-"));
fs.mkdirSync(path.join(aiAssetsRoot, "session-1"), { recursive: true });
fs.writeFileSync(
  path.join(aiAssetsRoot, "session-1", "asset-row-1.png"),
  PNG_BYTES,
);
const AI_ASSET_URL = "/ai-assets/session-1/asset-row-1.png";
const referencePath = path.join(aiAssetsRoot, "reference.png");
fs.writeFileSync(referencePath, PNG_BYTES);

const chromeCandidates = [
  process.env.CAMXORA_CHROME_PATH,
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].filter(Boolean);
const executablePath = chromeCandidates.find((candidate) => fs.existsSync(candidate));
if (!executablePath) {
  throw new Error(
    "No Chrome/Chromium found for the UI test. Set CAMXORA_CHROME_PATH.",
  );
}

const mime = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".webp": "image/webp",
  ".svg": "image/svg+xml",
  ".wasm": "application/wasm",
  ".mp3": "audio/mpeg",
  ".obj": "text/plain; charset=utf-8",
};

const server = http.createServer((request, response) => {
  const url = new URL(request.url ?? "/", "http://localhost");
  const relative = decodeURIComponent(url.pathname).replace(/^\/+/, "");
  if (url.pathname.startsWith("/ai-assets/")) {
    const file = path.resolve(
      aiAssetsRoot,
      url.pathname.slice("/ai-assets/".length),
    );
    if (!file.startsWith(aiAssetsRoot) || !fs.existsSync(file)) {
      response.writeHead(404).end("not found");
      return;
    }
    response.writeHead(200, { "Content-Type": "image/png" });
    fs.createReadStream(file).pipe(response);
    return;
  }
  const file = path.resolve(dist, relative || "index.html");
  if (!file.startsWith(dist)) {
    response.writeHead(403).end("forbidden");
    return;
  }
  const target =
    fs.existsSync(file) && fs.statSync(file).isFile()
      ? file
      : path.join(dist, "index.html");
  response.writeHead(200, {
    "Content-Type":
      mime[path.extname(target).toLowerCase()] ?? "application/octet-stream",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Cross-Origin-Resource-Policy": "cross-origin",
  });
  fs.createReadStream(target).pipe(response);
});
await new Promise((resolve) => server.listen(4182, "127.0.0.1", resolve));

const browser = await chromium.launch({
  headless: true,
  executablePath,
  args: ["--autoplay-policy=no-user-gesture-required"],
});
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
page.on("console", (message) => {
  if (message.type() === "error") errors.push(message.text());
});

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function wavDataUrl(seconds = 0.6, sampleRate = 8000) {
  const samples = Math.max(1, Math.floor(seconds * sampleRate));
  const dataSize = samples * 2;
  const buffer = Buffer.alloc(44 + dataSize);
  buffer.write("RIFF", 0);
  buffer.writeUInt32LE(36 + dataSize, 4);
  buffer.write("WAVE", 8);
  buffer.write("fmt ", 12);
  buffer.writeUInt32LE(16, 16);
  buffer.writeUInt16LE(1, 20);
  buffer.writeUInt16LE(1, 22);
  buffer.writeUInt32LE(sampleRate, 24);
  buffer.writeUInt32LE(sampleRate * 2, 28);
  buffer.writeUInt16LE(2, 32);
  buffer.writeUInt16LE(16, 34);
  buffer.write("data", 36);
  buffer.writeUInt32LE(dataSize, 40);
  for (let index = 0; index < samples; index += 1) {
    const value = Math.round(
      Math.sin((2 * Math.PI * 220 * index) / sampleRate) * 12000,
    );
    buffer.writeInt16LE(value, 44 + index * 2);
  }
  return `data:audio/wav;base64,${buffer.toString("base64")}`;
}

await page.addInitScript(() => {
  window.__requests = [];
  window.__cancels = [];
  window.__acks = [];
  window.__commandHandlers = [];
  window.__critiques = [];
  window.__reports = [];
  window.__sendCommand = (command) => {
    for (const handler of window.__commandHandlers) handler(command);
  };
  window.__eventHandler = null;
  window.__nextTask = 0;
  window.camxoraVizzy = {
    version: 1,
    platform: "camxora-desktop",
    saveProject: async () => null,
    openProject: async () => null,
    notifyDirty: () => {},
    reportState: () => {},
    acknowledge: (payload) => {
      window.__acks.push(payload);
    },
    exportChunk: async () => ({ bytes: 0 }),
    exportProgress: () => {},
    exportFinished: () => {},
    aiReply: () => {},
    aiStart: async (request) => {
      window.__requests.push(request);
      window.__nextTask += 1;
      return { sessionId: `session-${window.__nextTask}`, taskId: `task-${window.__nextTask}` };
    },
    aiCancel: async (taskId) => {
      window.__cancels.push(taskId);
      return { cancelled: true };
    },
    aiCritique: async (request) => {
      window.__critiques.push(request);
      return {
        score: 6.5,
        verdict: "Good structure",
        issues: [],
        repairs: [],
      };
    },
    saveBuildReport: async (report) => {
      window.__reports.push(report);
      return { path: "C:\\Users\\test\\ai-builds\\ai-build-task-1.json" };
    },
    openBuildReport: async () => true,
    onAiEvent: (handler) => {
      window.__eventHandler = handler;
      return () => {};
    },
    onCommand: (handler) => {
      window.__commandHandlers.push(handler);
      return () => {};
    },
  };
});

try {
  await page.goto("http://127.0.0.1:4182/index.html", {
    waitUntil: "domcontentloaded",
    timeout: 60_000,
  });
  await page.waitForSelector("#ai-panel .ai-composer", { timeout: 30_000 });
  await page.waitForFunction(
    () => document.querySelector("#app")?.dataset.layout === "1",
    undefined,
    { timeout: 30_000 },
  );

  const geometry = await page.evaluate(() => {
    const box = (selector) => {
      const node = document.querySelector(selector);
      if (!node) return null;
      const rect = node.getBoundingClientRect();
      return {
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        top: Math.round(rect.top),
        bottom: Math.round(rect.bottom),
        height: Math.round(rect.height),
      };
    };
    return {
      leftColumn: box("#left-column"),
      stage: box("#stage-wrap"),
      inspector: box("#inspector"),
      timeline: box("#timeline-wrap"),
      status: box("#status"),
      panel: box("#ai-panel"),
    };
  });
  assert(geometry.leftColumn, "left column is missing");
  assert(geometry.timeline && geometry.stage, "preview or timeline is missing");
  assert(
    Math.abs(geometry.leftColumn.bottom - geometry.status.top) <= 2,
    "left column does not run to the status bar",
  );
  assert(
    Math.abs(geometry.timeline.left - geometry.stage.left) <= 2,
    "timeline does not start at the preview edge",
  );
  assert(
    Math.abs(geometry.timeline.right - geometry.inspector.right) <= 2,
    "timeline does not extend under the inspector",
  );
  assert(
    Math.abs(geometry.inspector.bottom - geometry.timeline.top) <= 2,
    "inspector does not end at the timeline",
  );
  assert(geometry.panel.height >= 300, "AI panel is too short");

  await page.evaluate((url) => {
    window.__sendCommand({
      v: 1,
      type: "load-audio",
      requestId: "scenario-2-audio",
      name: "scenario-2.wav",
      url,
    });
  }, wavDataUrl());
  await page.waitForFunction(
    () => {
      const status = window.__camxoraAiAudioStatus?.();
      if (status && status.loaded === true) return true;
      return window.__acks.some((ack) => ack.ok === false);
    },
    undefined,
    { timeout: 20_000 },
  );
  const audioError = await page.evaluate(
    () => window.__acks.find((ack) => ack.ok === false)?.error ?? null,
  );
  assert(!audioError, `audio load failed: ${audioError}`);
  const audioStatus = await page.evaluate(() =>
    window.__camxoraAiAudioStatus?.(),
  );
  assert(audioStatus.name === "scenario-2.wav", "audio track name was not exposed");
  assert(audioStatus.duration > 0.4, "audio track duration was not decoded");

  await page.setInputFiles("#ai-panel .ai-reference-input", referencePath);
  await page.waitForTimeout(50);
  const referenceAttached = await page.evaluate(
    () => document.querySelector("#ai-panel .ai-reference-name")?.textContent ?? "",
  );
  assert(referenceAttached.includes("reference.png"), "reference image was not attached");

  await page.fill("#ai-prompt", "Build a neon spectrum");
  await page.click("#ai-send");
  await page.waitForFunction(() => window.__requests.length === 1, undefined, {
    timeout: 10_000,
  });
  const request = await page.evaluate(() => window.__requests[0]);
  assert(request.prompt === "Build a neon spectrum", "prompt was not sent");
  assert(request.options.style === "Cinematic", "style option was not sent");
  assert(
    typeof request.referenceImage === "string" &&
      request.referenceImage.startsWith("data:image/png"),
    "reference image was not sent to the host",
  );
  assert(
    request.composition?.schemaVersion === 1,
    "AI request did not include the semantic snapshot",
  );
  assert(
    Array.isArray(request.composition.layers) &&
      Array.isArray(request.composition.nodes),
    "semantic snapshot is missing layers/nodes",
  );
  assert(
    !JSON.stringify(request.composition).includes("data:"),
    "semantic snapshot leaked embedded asset bytes",
  );

  await page.evaluate(() => {
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: {
        event: "plan.created",
        data: {
          stages: [
            { id: "design", title: "Designing composition" },
            { id: "layers", title: "Creating layers" },
          ],
          recreation: {
            approximate: true,
            summary: "Dark stage with a circular spectrum",
            notes: ["Exact font is not identifiable"],
            template: { name: "Circular bass ring" },
          },
        },
      },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: {
        event: "asset.local",
        data: {
          planAssetId: "asset-hero",
          assetId: "asset-row-1",
          name: "Hero car",
          url: "/ai-assets/session-1/asset-row-1.png",
          width: 1,
          height: 1,
        },
      },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: { event: "stage.started", data: { stageId: "design", title: "Designing composition" } },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: {
        event: "stage.commands",
        data: {
          stageId: "design",
          commands: [{ op: "project.update", patch: { background: "#0b0b0f" } }],
        },
      },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: { event: "stage.completed", data: { stageId: "design" } },
    });
  });
  await page.waitForTimeout(50);

  // A finished stage is not a finished build; the label must stay "Building"
  // until the task itself completes or fails.
  const midBuildTitle = await page.evaluate(
    () => document.querySelector(".ai-progress-title")?.textContent ?? "",
  );
  assert(
    midBuildTitle !== "Build complete",
    `progress label claimed completion mid-build: ${midBuildTitle}`,
  );

  await page.evaluate(() => {
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: { event: "stage.started", data: { stageId: "layers", title: "Creating layers" } },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: {
        event: "stage.commands",
        data: {
          stageId: "layers",
          commands: [
            { op: "layer.create", ref: "layer-hero", name: "Hero layer" },
            {
              op: "node.create",
              ref: "node-hero",
              kind: "media",
              name: "Hero car",
              layerId: "layer-hero",
              assetId: "asset-hero",
            },
          ],
        },
      },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: { event: "stage.completed", data: { stageId: "layers" } },
    });
    window.__eventHandler({
      taskId: "task-1",
      sessionId: "session-1",
      event: {
        event: "task.completed",
        data: {
          summary: "Ready for review.",
          canUndo: true,
          usage: { calls: 2, cost: 0.0003 },
        },
      },
    });
    window.__undoCalled = false;
    const originalUndo = window.editHistory.undo;
    window.editHistory.undo = () => {
      window.__undoCalled = true;
      originalUndo.call(window.editHistory);
    };
  });
  await page.waitForTimeout(100);

  const completed = await page.evaluate(() => ({
    status: document.querySelector("#ai-panel").dataset.status,
    busy: document.querySelector("#ai-panel").dataset.busy,
    stages: document.querySelectorAll(".ai-stage").length,
    done: document.querySelectorAll(".ai-stage-done").length,
    message: [...document.querySelectorAll(".ai-message-body")].map(
      (node) => node.textContent,
    ),
    undoVisible: !document.querySelector("#ai-panel .ai-result-actions")?.hidden,
    notice: document.querySelector("#ai-notice")?.textContent ?? "",
    noticeHidden: document.querySelector("#ai-notice")?.hidden ?? true,
  }));
  assert(completed.stages === 2, "plan stages were not rendered");
  assert(completed.done === 2, "stage completion was not rendered");
  assert(
    completed.noticeHidden === false &&
      completed.notice.includes("approximation") &&
      completed.notice.includes("Exact font"),
    "reference approximation was not disclosed",
  );
  assert(completed.status === "ready" && completed.busy === "false", "task did not finish");
  assert(completed.message.some((text) => text?.includes("Ready for review")), "summary missing");
  assert(
    completed.message.some((text) => text?.includes("Estimated model cost")),
    "usage estimate missing",
  );
  assert(completed.undoVisible, "undo action is not visible");

  await page.waitForFunction(() => window.__critiques.length === 1, undefined, {
    timeout: 15_000,
  });
  const critique = await page.evaluate(() => window.__critiques[0]);
  assert(
    critique.prompt === "Build a neon spectrum",
    "quality review did not receive the build prompt",
  );
  assert(
    typeof critique.image === "string" &&
      critique.image.startsWith("data:image/jpeg"),
    "quality review did not capture the rendered frame",
  );
  const qualityMessage = await page.evaluate(() =>
    [...document.querySelectorAll(".ai-message-body")].some((node) =>
      node.textContent?.includes("Quality 6.5/10"),
    ),
  );
  assert(qualityMessage, "quality score was not shown in the panel");

  await page.waitForFunction(
    () => window.__reports.some((report) => report.quality),
    undefined,
    { timeout: 15_000 },
  );
  const report = await page.evaluate(() => window.__reports.at(-1));
  assert(
    report.prompt === "Build a neon spectrum" &&
      report.quality?.score === 6.5 &&
      Array.isArray(report.stages) &&
      report.stages.length >= 2 &&
      report.composition?.schemaVersion === 1,
    "build report did not include the prompt, stages, quality and composition",
  );
  const reportButton = await page.evaluate(() =>
    [...document.querySelectorAll(".ai-result-button")].some(
      (node) => node.textContent === "Build JSON" && !node.hidden,
    ),
  );
  assert(reportButton, "Build JSON action was not shown");

  const copyable = await page.evaluate(() => {
    const node = document.querySelector(".ai-message-body");
    if (!node) return null;
    const range = document.createRange();
    range.selectNodeContents(node);
    const selection = window.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
    return {
      text: selection?.toString().slice(0, 40) ?? "",
      userSelect: getComputedStyle(node).userSelect,
    };
  });
  assert(
    copyable && copyable.userSelect === "text" && copyable.text.length > 0,
    "AI messages are not selectable",
  );
  const copyButton = page.locator(".ai-message-copy").first();
  assert(await copyButton.count(), "AI messages have no copy button");
  await copyButton.click();
  await page.waitForFunction(
    () => document.querySelector(".ai-message-copy")?.textContent === "Copied",
    undefined,
    { timeout: 5000 },
  );

  await page.click('#rail [data-panel="media"]');
  await page.waitForTimeout(100);
  const media = await page.evaluate(() => ({
    names: [...document.querySelectorAll("#tree .media-name")].map(
      (node) => node.textContent,
    ),
    urls: [...document.querySelectorAll("#tree .media-item img")].map(
      (node) => node.getAttribute("src"),
    ),
  }));
  assert(media.names.includes("Hero car"), "generated asset is missing from Media");
  assert(
    media.urls.some((url) => url?.startsWith("/ai-assets/")),
    "generated asset thumbnail has no stable URL",
  );

  await page.click("#ai-panel .ai-result-button");
  assert(
    await page.evaluate(() => window.__undoCalled === true),
    "Undo AI build did not call editor history",
  );
  const assetsAfterUndo = await page.evaluate(() => {
    const test = window.__vizzyTest;
    if (!test) return [];
    const snapshot = JSON.parse(test.readProjectJson());
    return (snapshot.assets ?? []).map((asset) => asset.name ?? "");
  });
  assert(
    !assetsAfterUndo.includes("Hero car"),
    "undo did not remove the asset from the project",
  );

  await page.evaluate(() => window.editHistory.redo());
  await page.waitForTimeout(100);
  const savedProject = await page.evaluate(() =>
    window.__vizzyTest.readProjectJson(),
  );
  const beforeReopen = JSON.parse(savedProject);
  const savedAsset = beforeReopen.assets.find(
    (asset) => asset.url === "/ai-assets/session-1/asset-row-1.png",
  );
  assert(savedAsset, "saved project lost the stable asset URL");
  const savedNode = beforeReopen.nodes.find((node) => node.name === "Hero car");
  assert(
    savedNode && savedNode.props?.assetId === savedAsset.id,
    "saved project lost the asset binding",
  );

  await page.evaluate((json) => {
    window.__sendCommand({
      v: 1,
      type: "open-project",
      requestId: "reopen-1",
      path: "scenario-4.camxora.json",
      name: "Scenario 4",
      json,
    });
  }, savedProject);
  await page.waitForTimeout(300);

  const reopened = await page.evaluate(() =>
    JSON.parse(window.__vizzyTest.readProjectJson()),
  );
  const reopenedAsset = reopened.assets.find(
    (asset) => asset.url === "/ai-assets/session-1/asset-row-1.png",
  );
  assert(reopenedAsset, "reopened project lost the stable asset URL");
  const reopenedNode = reopened.nodes.find((node) => node.name === "Hero car");
  assert(
    reopenedNode && reopenedNode.props?.assetId === reopenedAsset.id,
    "reopened project lost the asset binding",
  );
  const reopenedMedia = await page.evaluate(() =>
    [...document.querySelectorAll("#tree .media-name")].map(
      (node) => node.textContent,
    ),
  );
  assert(
    reopenedMedia.includes("Hero car"),
    "reopened project did not restore the Media entry",
  );
  const imageLoaded = await page.evaluate(async (url) => {
    const response = await fetch(url);
    return response.ok && (await response.arrayBuffer()).byteLength > 0;
  }, "/ai-assets/session-1/asset-row-1.png");
  assert(imageLoaded, "stable /ai-assets URL did not render after reopen");

  await page.fill("#ai-prompt", "Make it red");
  await page.click("#ai-send");
  await page.waitForFunction(() => window.__requests.length === 2, undefined, {
    timeout: 10_000,
  });
  await page.click("#ai-stop");
  await page.waitForFunction(() => window.__cancels.length === 1, undefined, {
    timeout: 10_000,
  });
  await page.evaluate(() => {
    window.__eventHandler({
      taskId: "task-2",
      sessionId: "session-2",
      event: { event: "task.cancelled", data: {} },
    });
  });
  const cancelled = await page.evaluate(() => ({
    status: document.querySelector("#ai-panel").dataset.status,
    busy: document.querySelector("#ai-panel").dataset.busy,
  }));
  assert(cancelled.status === "stopped" && cancelled.busy === "false", "cancel did not settle");

  await page.click(".ai-head-actions .ai-icon-button:last-child");
  const collapsed = await page.evaluate(() =>
    Math.round(document.querySelector("#ai-panel").getBoundingClientRect().height),
  );
  assert(collapsed < 50, "AI panel did not collapse");

  // Dedicated AI Studio page: promotes the panel and the live preview, then
  // restores both into the editor grid when it closes.
  await page.click("#ai-collapse");
  await page.click("#rail-ai-studio");
  await page.waitForTimeout(200);
  const studioPage = await page.evaluate(() => {
    const box = (selector) => {
      const node = document.querySelector(selector);
      if (!node) return null;
      const rect = node.getBoundingClientRect();
      return {
        width: Math.round(rect.width),
        height: Math.round(rect.height),
      };
    };
    return {
      hidden: document.querySelector("#ai-studio-page")?.hidden,
      panelParent: document.querySelector("#ai-panel")?.parentElement?.id,
      stageParent: document.querySelector("#stage-wrap")?.parentElement?.id,
      layout: document.querySelector("#ai-panel")?.dataset.layout,
      panel: box("#ai-panel"),
      stage: box("#stage-wrap"),
      composer: box("#ai-panel .ai-composer"),
    };
  });
  assert(studioPage.hidden === false, "AI Studio page did not open");
  assert(
    studioPage.panelParent === "ai-page-panel",
    "AI panel was not moved into the page",
  );
  assert(
    studioPage.stageParent === "ai-page-stage",
    "preview was not moved into the page",
  );
  assert(studioPage.layout === "page", "page layout flag is missing");
  assert(
    studioPage.panel && studioPage.panel.width > 600,
    `AI panel is still narrow on the page: ${JSON.stringify(studioPage.panel)}`,
  );
  assert(
    studioPage.stage && studioPage.stage.width > 300 && studioPage.stage.height > 200,
    `preview did not fill the page: ${JSON.stringify(studioPage.stage)}`,
  );
  assert(
    studioPage.composer && studioPage.composer.width > 280,
    `composer is too narrow: ${JSON.stringify(studioPage.composer)}`,
  );

  await page.click("#ai-page-close");
  await page.waitForTimeout(200);
  const closedPage = await page.evaluate(() => ({
    hidden: document.querySelector("#ai-studio-page")?.hidden,
    panelParent: document.querySelector("#ai-panel")?.parentElement?.id,
    stageParent: document.querySelector("#stage-wrap")?.parentElement?.id,
    layout: document.querySelector("#ai-panel")?.getAttribute("data-layout"),
  }));
  assert(closedPage.hidden === true, "AI Studio page did not close");
  assert(
    closedPage.panelParent === "left-column",
    "AI panel was not restored to the editor",
  );
  assert(
    closedPage.stageParent === "app",
    "preview was not restored to the editor",
  );
  assert(closedPage.layout === null, "page layout flag was not cleared");

  assert(errors.length === 0, `browser errors: ${errors.join(" | ")}`);
  console.log(
    JSON.stringify({
      ok: true,
      geometry,
      request,
      completed,
      cancelled,
      collapsed,
      studioPage,
      closedPage,
      scenario4: { stableUrl: true, reopened: true, rendered: true },
    }),
  );
} finally {
  await browser.close();
  server.close();
  fs.rmSync(aiAssetsRoot, { recursive: true, force: true });
}

/* global HTMLButtonElement, document, window */
/**
 * Rendered golden-set regression.
 *
 * Loads the built editor, applies the deterministic plan for each composition
 * recipe with local fixture assets, captures a frame at 2s and checks the
 * frame is not blown out, flat or grayscale. Screenshots are written to
 * `artifacts/ai-studio-golden/` for review.
 *
 * Requires `npm run vizzy:build`. Images are generated in-page, so the test
 * does not depend on the backend or on generated assets.
 */
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

import { chromium } from "playwright";

const root = process.cwd();
const dist = path.join(root, "vizzy-dist");
const fixtures = path.join(root, "tests", "fixtures", "ai-studio-golden.json");
const artifacts = path.join(root, "artifacts", "ai-studio-golden");

if (!fs.existsSync(path.join(dist, "index.html"))) {
  throw new Error("vizzy-dist/index.html is missing; run `npm run vizzy:build` first.");
}
if (!fs.existsSync(fixtures)) {
  throw new Error("tests/fixtures/ai-studio-golden.json is missing.");
}
fs.mkdirSync(artifacts, { recursive: true });

const cases = JSON.parse(fs.readFileSync(fixtures, "utf8"));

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
  throw new Error("No Chrome/Chromium found. Set CAMXORA_CHROME_PATH.");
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
  const file = path.resolve(dist, relative || "index.html");
  if (!file.startsWith(dist)) {
    response.writeHead(403).end("forbidden");
    return;
  }
  const target = fs.existsSync(file) && fs.statSync(file).isFile() ? file : path.join(dist, "index.html");
  response.writeHead(200, {
    "Content-Type": mime[path.extname(target).toLowerCase()] ?? "application/octet-stream",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Cross-Origin-Resource-Policy": "cross-origin",
  });
  fs.createReadStream(target).pipe(response);
});
await new Promise((resolve) => server.listen(4183, "127.0.0.1", resolve));

const browser = await chromium.launch({
  headless: true,
  executablePath,
  args: ["--autoplay-policy=no-user-gesture-required"],
});

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function generatedAssets() {
  // Background: dark neon city-ish gradient with a few bright structures.
  const background = document.createElement("canvas");
  background.width = 1280;
  background.height = 720;
  const bg = background.getContext("2d");
  const gradient = bg.createLinearGradient(0, 0, 1280, 720);
  gradient.addColorStop(0, "#05070d");
  gradient.addColorStop(0.5, "#1b1040");
  gradient.addColorStop(1, "#03141c");
  bg.fillStyle = gradient;
  bg.fillRect(0, 0, 1280, 720);
  bg.fillStyle = "#00e5ff";
  bg.fillRect(90, 120, 70, 420);
  bg.fillStyle = "#ff2bd6";
  bg.fillRect(1120, 80, 60, 500);
  bg.fillStyle = "rgba(124,43,255,0.35)";
  bg.beginPath();
  bg.ellipse(640, 560, 520, 110, 0, 0, Math.PI * 2);
  bg.fill();

  // Foreground: transparent canvas with a bright car-like silhouette.
  const car = document.createElement("canvas");
  car.width = 1280;
  car.height = 720;
  const fg = car.getContext("2d");
  fg.fillStyle = "#0b0b12";
  fg.beginPath();
  fg.moveTo(280, 500);
  fg.bezierCurveTo(360, 380, 520, 340, 700, 360);
  fg.bezierCurveTo(860, 380, 1000, 430, 1040, 520);
  fg.lineTo(980, 560);
  fg.lineTo(340, 560);
  fg.closePath();
  fg.fill();
  fg.fillStyle = "#00e5ff";
  fg.fillRect(760, 430, 150, 26);
  fg.fillStyle = "#ff2bd6";
  fg.beginPath();
  fg.arc(400, 560, 58, 0, Math.PI * 2);
  fg.arc(920, 560, 58, 0, Math.PI * 2);
  fg.fill();

  return {
    background: background.toDataURL("image/png"),
    car: car.toDataURL("image/png"),
  };
}

const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
page.on("console", (message) => {
  if (message.type() === "error") errors.push(message.text());
});

await page.addInitScript(() => {
  window.__requests = [];
  window.__eventHandler = null;
  window.__nextTask = 0;
  window.camxoraVizzy = {
    version: 1,
    platform: "camxora-desktop",
    saveProject: async () => null,
    openProject: async () => null,
    notifyDirty: () => {},
    reportState: () => {},
    acknowledge: () => {},
    exportChunk: async () => ({ bytes: 0 }),
    exportProgress: () => {},
    exportFinished: () => {},
    aiReply: () => {},
    aiStart: async (request) => {
      window.__requests.push(request);
      window.__nextTask += 1;
      return {
        sessionId: `golden-session-${window.__nextTask}`,
        taskId: `golden-task-${window.__nextTask}`,
      };
    },
    aiCancel: async () => ({ cancelled: true }),
    aiCritique: async () => ({
      score: 8,
      verdict: "Golden fixture",
      issues: [],
      repairs: [],
    }),
    onAiEvent: (handler) => {
      window.__eventHandler = handler;
      return () => {};
    },
    onCommand: () => () => {},
  };
});

const results = [];
try {
  await page.goto("http://127.0.0.1:4183/index.html", {
    waitUntil: "domcontentloaded",
    timeout: 60_000,
  });
  await page.waitForSelector("#ai-panel .ai-composer", { timeout: 30_000 });
  await page.waitForFunction(
    () => document.querySelector("#app")?.dataset.layout === "1",
    undefined,
    { timeout: 30_000 },
  );

  for (const [index, testCase] of cases.entries()) {
    if (index > 0) {
      await page.reload({ waitUntil: "domcontentloaded" });
    }
    await page.waitForSelector("#ai-panel .ai-composer", { timeout: 30_000 });
    await page.waitForFunction(
      () => document.querySelector("#app")?.dataset.layout === "1",
      undefined,
      { timeout: 30_000 },
    );
    await page.waitForTimeout(400);

    const assets = await page.evaluate(generatedAssets);
    await page.fill("#ai-prompt", `golden ${testCase.recipe}`);
    await page.waitForFunction(
      () => {
        const send = document.querySelector("#ai-send");
        return send instanceof HTMLButtonElement && !send.disabled;
      },
      undefined,
      { timeout: 10_000 },
    );
    await page.click("#ai-send");
    await page.waitForFunction(() => window.__requests.length === 1, undefined, {
      timeout: 10_000,
    });

    await page.evaluate((data) => {
      const send = (event, payload) =>
        window.__eventHandler({
          taskId: "golden-task-1",
          sessionId: "golden-session-1",
          event: { event, data: payload },
        });
      send("plan.created", {
        stages: data.stages.map((stage) => ({ id: stage.id, title: stage.title })),
        recreation: null,
      });
      for (const asset of data.assets) {
        send("asset.local", {
          planAssetId: asset.planAssetId,
          name: asset.name,
          url: asset.category === "background" ? data.urls.background : data.urls.car,
          width: 1280,
          height: 720,
        });
      }
      for (const stage of data.stages) {
        send("stage.started", { stageId: stage.id, title: stage.title });
        if (stage.commands.length > 0) {
          send("stage.commands", { stageId: stage.id, commands: stage.commands });
        }
        send("stage.completed", { stageId: stage.id });
      }
      send("task.completed", {
        summary: "Golden fixture complete",
        canUndo: true,
        usage: { calls: 0, cost: 0 },
      });
    }, {
      stages: testCase.stages,
      assets: testCase.assets,
      urls: {
        background: assets.background,
        car: assets.car,
      },
    });

    await page.waitForFunction(
      () => document.querySelector("#ai-panel")?.dataset.status === "ready",
      undefined,
      { timeout: 30_000 },
    );
    await page.waitForTimeout(200);

    const metrics = await page.evaluate(() => {
      const stage = document.querySelector("#stage");
      if (!stage || !stage.width || !stage.height) return null;
      const canvas = document.createElement("canvas");
      canvas.width = 480;
      canvas.height = 270;
      const context = canvas.getContext("2d", { willReadFrequently: true });
      context.drawImage(stage, 0, 0, canvas.width, canvas.height);
      const data = context.getImageData(0, 0, canvas.width, canvas.height).data;
      let sum = 0;
      let sumSq = 0;
      let white = 0;
      let colorful = 0;
      let count = 0;
      for (let offset = 0; offset < data.length; offset += 4) {
        const r = data[offset];
        const g = data[offset + 1];
        const b = data[offset + 2];
        const luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        sum += luma;
        sumSq += luma * luma;
        if (luma > 245) white += 1;
        colorful += Math.max(r, g, b) - Math.min(r, g, b);
        count += 1;
      }
      const mean = sum / count;
      const variance = sumSq / count - mean * mean;
      return {
        mean: Math.round(mean * 10) / 10,
        stdDev: Math.round(Math.sqrt(Math.max(0, variance)) * 10) / 10,
        whiteRatio: Math.round((white / count) * 1000) / 1000,
        colorfulness: Math.round((colorful / count) * 10) / 10,
      };
    });

    assert(metrics, `${testCase.recipe}: stage canvas is unavailable`);
    assert(
      metrics.whiteRatio < 0.55,
      `${testCase.recipe}: frame is blown out (white ratio ${metrics.whiteRatio})`,
    );
    assert(
      metrics.colorfulness > 4,
      `${testCase.recipe}: frame looks grayscale (${metrics.colorfulness})`,
    );
    assert(
      metrics.stdDev > 8,
      `${testCase.recipe}: frame is flat (std dev ${metrics.stdDev})`,
    );
    assert(
      metrics.mean > 4 && metrics.mean < 245,
      `${testCase.recipe}: frame exposure is unusable (mean ${metrics.mean})`,
    );

    const shot = path.join(artifacts, `${String(index + 1).padStart(2, "0")}-${testCase.recipe}.png`);
    await page.locator("#stage").screenshot({ path: shot });
    results.push({ recipe: testCase.recipe, metrics, screenshot: shot });
  }

  assert(errors.length === 0, `browser errors: ${errors.join(" | ")}`);
  console.log(JSON.stringify({ ok: true, cases: results }));
} finally {
  await browser.close();
  server.close();
}

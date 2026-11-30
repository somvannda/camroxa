/**
 * AI Visualizer Studio E2E.
 *
 * Proves the real shell → IPC → host → editor bridge path:
 *   - capability registry + snapshot + validation
 *   - one AI command batch (layer, spectrum, effect, project background)
 *   - one grouped undo / redo
 *   - save → open → save semantic round-trip
 *
 * Requires `npm run build` and `npm run vizzy:build` first.
 */
import fs from "node:fs";
import path from "node:path";
import { _electron as electron } from "playwright";

const root = process.cwd();
const artifacts = path.join(root, "artifacts", "vizzy-ai");
const userData = path.join(artifacts, "user-data");
fs.mkdirSync(artifacts, { recursive: true });
fs.rmSync(userData, { recursive: true, force: true });

const VOLATILE_RUNTIME_PROPS = new Set(["currentData", "cumulativeData", "cumMult"]);

function normalise(node) {
  if (Array.isArray(node)) return node.map(normalise);
  if (node && typeof node === "object") {
    const output = {};
    for (const key of Object.keys(node)) {
      if (VOLATILE_RUNTIME_PROPS.has(key)) continue;
      output[key] = normalise(node[key]);
    }
    return output;
  }
  return node;
}

function semantic(value) {
  const snapshot = normalise(
    JSON.parse(typeof value === "string" ? value : JSON.stringify(value)),
  );
  delete snapshot.savedAt;
  const sort = (input) => {
    if (Array.isArray(input)) return input.map(sort);
    if (input && typeof input === "object") {
      const output = {};
      for (const key of Object.keys(input).sort()) output[key] = sort(input[key]);
      return output;
    }
    return input;
  };
  return JSON.stringify(sort(snapshot));
}

function log(value) {
  console.log(JSON.stringify(value));
}

function fail(message) {
  throw new Error(message);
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

function inView(script) {
  return app.evaluate(async ({ webContents }, source) => {
    const target = webContents
      .getAllWebContents()
      .find((contents) => contents.getURL().startsWith("camxora-vizzy://"));
    if (!target) return null;
    return target.executeJavaScript(source, true);
  }, script);
}

async function poll(window, fn, label, timeoutMs = 90_000, intervalMs = 400) {
  const deadline = Date.now() + timeoutMs;
  let last;
  while (Date.now() < deadline) {
    last = await window.evaluate(fn);
    if (last) return last;
    await window.waitForTimeout(intervalMs);
  }
  fail(`Timed out waiting for ${label} (last: ${JSON.stringify(last)})`);
}

try {
  const window = await app.firstWindow();
  await window.waitForLoadState("domcontentloaded");
  await window.getByRole("link", { name: "Vizzy" }).click();
  await window
    .getByRole("button", { name: "Save project", exact: true })
    .waitFor({ timeout: 15_000 });

  await poll(
    window,
    async () => {
      const result = await window.camxora.vizzy.state();
      return result?.ok && result.data.attached && result.data.ready ? result.data : null;
    },
    "the hosted editor to report ready",
  );

  const capabilities = await window.evaluate(async () =>
    window.camxora.vizzy.ai.capabilities(),
  );
  if (!capabilities.ok) fail(`ai.capabilities failed: ${JSON.stringify(capabilities)}`);
  const registry = capabilities.data.registry;
  if (!registry || registry.nodeTypes.length !== 31) {
    fail(`Expected 31 node types, got ${registry?.nodeTypes?.length}`);
  }
  if (registry.effects.length !== 66) {
    fail(`Expected 66 effects, got ${registry.effects.length}`);
  }

  const before = await window.evaluate(async () => window.camxora.vizzy.ai.snapshot());
  if (!before.ok) fail(`ai.snapshot failed: ${before.error.message}`);
  if (before.data.snapshot.format !== "studio-project") {
    fail("ai.snapshot did not return a studio-project");
  }

  const validateBefore = await window.evaluate(async () =>
    window.camxora.vizzy.ai.validate(),
  );
  if (!validateBefore.ok || validateBefore.data.ok !== true) {
    fail(`Initial composition validation failed: ${JSON.stringify(validateBefore)}`);
  }

  const batch = {
    v: 1,
    groupId: "e2e-ai-group",
    transactionId: "e2e-ai-transaction",
    label: "AI E2E batch",
    registryVersion: registry.registryVersion,
    expectedRevision: before.data.revision,
    commands: [
      { id: "layer", op: "layer.create", ref: "e2e-layer", name: "AI E2E Layer" },
      {
        id: "node",
        op: "node.create",
        ref: "e2e-node",
        kind: "effects",
        name: "AI E2E Spectrum",
        layerId: "e2e-layer",
      },
      {
        id: "effect",
        op: "effect.create",
        type: "invert",
        targets: ["global"],
        params: { strength: 0.5 },
      },
      {
        id: "project",
        op: "project.update",
        patch: { background: "#101020" },
      },
    ],
  };

  const applied = await window.evaluate(
    async (commandBatch) => window.camxora.vizzy.ai.apply(commandBatch),
    batch,
  );
  if (!applied.ok || applied.data.ok !== true) {
    fail(`ai.apply failed: ${JSON.stringify(applied)}`);
  }
  const idMap = applied.data.idMap;
  if (!idMap["e2e-layer"] || !idMap["e2e-node"]) {
    fail(`ai.apply did not return the expected idMap: ${JSON.stringify(idMap)}`);
  }

  const after = await window.evaluate(async () => window.camxora.vizzy.ai.snapshot());
  if (!after.ok) fail(`post-apply snapshot failed: ${after.error.message}`);
  if (after.data.revision === before.data.revision) {
    fail("The composition revision did not change after ai.apply");
  }
  const afterSnapshot = after.data.snapshot;
  const layer = afterSnapshot.layers.find((entry) => entry.name === "AI E2E Layer");
  const node = afterSnapshot.nodes.find((entry) => entry.name === "AI E2E Spectrum");
  const effect = afterSnapshot.effects.find((entry) => entry.type === "invert");
  if (!layer || !node || !effect) {
    fail("Applied layers/node/effect are missing from the snapshot");
  }
  if (afterSnapshot.project.background !== "#101020") {
    fail(`Background was ${afterSnapshot.project.background}, expected #101020`);
  }

  const validateAfter = await window.evaluate(async () =>
    window.camxora.vizzy.ai.validate(),
  );
  if (!validateAfter.ok || validateAfter.data.ok !== true) {
    fail(`Post-apply validation failed: ${JSON.stringify(validateAfter)}`);
  }

  await inView("window.editHistory.undo(); true");
  const undone = await window.evaluate(async () => window.camxora.vizzy.ai.snapshot());
  if (!undone.ok) fail("snapshot after undo failed");
  if (undone.data.snapshot.layers.some((entry) => entry.name === "AI E2E Layer")) {
    fail("Undo did not remove the AI layer");
  }
  if (undone.data.snapshot.nodes.some((entry) => entry.name === "AI E2E Spectrum")) {
    fail("Undo did not remove the AI node");
  }
  if (undone.data.snapshot.project.background !== "#000000") {
    fail("Undo did not restore the project background");
  }

  await inView("window.editHistory.redo(); true");
  const redone = await window.evaluate(async () => window.camxora.vizzy.ai.snapshot());
  if (!redone.ok) fail("snapshot after redo failed");
  if (!redone.data.snapshot.layers.some((entry) => entry.name === "AI E2E Layer")) {
    fail("Redo did not restore the AI layer");
  }

  const firstJson = await inView("window.__vizzyTest.readProjectJson()");
  if (typeof firstJson !== "string") fail("Could not read the live project JSON");

  const saved = await window.evaluate(async () => window.camxora.vizzy.save());
  if (!saved.ok) fail(`vizzy:save failed: ${saved.error.message}`);
  const opened = await window.evaluate(
    async (filePath) => window.camxora.vizzy.openPath(filePath),
    saved.data.path,
  );
  if (!opened.ok) fail(`vizzy:open-path failed: ${opened.error.message}`);

  const secondJson = await inView("window.__vizzyTest.readProjectJson()");
  if (typeof secondJson !== "string") fail("Could not read the reopened project JSON");
  if (semantic(firstJson) !== semantic(secondJson)) {
    fail("AI save → open round-trip is not semantically identical");
  }

  const savedAgain = await window.evaluate(async () => window.camxora.vizzy.save());
  if (!savedAgain.ok) fail(`second vizzy:save failed: ${savedAgain.error.message}`);
  const thirdJson = await inView("window.__vizzyTest.readProjectJson()");
  if (semantic(secondJson) !== semantic(thirdJson)) {
    fail("AI open → save round-trip is not semantically identical");
  }

  log({
    ok: true,
    registryVersion: registry.registryVersion,
    nodeTypes: registry.nodeTypes.length,
    effects: registry.effects.length,
    revisionBefore: before.data.revision,
    revisionAfter: after.data.revision,
    idMap,
    undo: true,
    redo: true,
    roundTrip: true,
    savedPath: saved.data.path,
    nodeCount: opened.data.nodeCount,
  });
} finally {
  await app.close();
}

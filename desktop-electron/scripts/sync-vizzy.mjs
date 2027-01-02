#!/usr/bin/env node
/**
 * Vendor the real Rea/Vizzy editor into `desktop-electron/vizzy/`.
 *
 * The Rea editor lives outside this repository (no remote), so the port vendors
 * a reviewed copy instead of using a submodule. This script is the only writer:
 * re-running it reproduces the tree byte-for-byte from the same source, applies
 * the documented patch set, and records the source path, date and a content hash
 * in `vizzy/UPSTREAM.md`.
 *
 * Usage:
 *   node scripts/sync-vizzy.mjs
 *   node scripts/sync-vizzy.mjs --source "G:/Developments/Rea/editor"
 *   node scripts/sync-vizzy.mjs --check     # verify the vendored hash only
 *
 * Layout after a run:
 *   vizzy/
 *     UPSTREAM.md          provenance + hash (generated)
 *     package.json         Rea deps, pinned by package-lock.json (generated)
 *     package-lock.json    copied verbatim
 *     index.html           copied, entry script repointed (patch)
 *     tsconfig.json        copied
 *     vite.config.ts       generated: base "./", outDir ../vizzy-dist
 *     src/**               copied; src/host/* comes from vizzy/patches
 *     src/ai/**            Camxora-owned; preserved across syncs
 *     public/**            pruned copy (no 265 MB reference corpus)
 *     patches/             the patch set, source of truth (never overwritten)
 */
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(here, "..");
const repoRoot = path.resolve(appRoot, "..");

const DEFAULT_SOURCE = "G:/Developments/Rea/editor";

/** Files copied from the Rea root, verbatim. */
const ROOT_FILES = ["index.html", "tsconfig.json", "package.json", "package-lock.json"];

/**
 * `public/` is 276 MB upstream; `creations/` alone is 265 MB of reference
 * captures that ship as test fixtures, not in the installer. Everything below is
 * what the editor loads at boot or from a first-party panel.
 */
const PUBLIC_DIRS = [
  "export",
  "fonts",
  "img",
  "lottie",
  "media",
  "models",
  "particles",
  "presets",
  "vendor",
];
const PUBLIC_FILES = ["favicon.svg"];

/**
 * Camxora-owned paths inside `vizzy/src`. The sync preserves these across a
 * Rea refresh; upstream folders with the same name never overwrite them.
 */
const PRESERVED_SRC = ["ai"];

/** Owned stylesheet linked from index.html after the base stylesheet. */
const AI_STYLE_LINK = "/src/ai/ai.css";

/** Files the sync script owns; `patches/` is authored here and never wiped. */

function parseArgs(argv) {
  const args = { check: false, source: process.env.VIZZY_SOURCE ?? DEFAULT_SOURCE };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--check") args.check = true;
    else if (arg === "--source") args.source = argv[(index += 1)];
    else if (arg.startsWith("--source=")) args.source = arg.slice("--source=".length);
    else if (arg === "--help" || arg === "-h") args.help = true;
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return args;
}

function usage() {
  process.stdout.write(
    [
      "Sync the Rea/Vizzy editor into desktop-electron/vizzy.",
      "",
      "  node scripts/sync-vizzy.mjs [--source <dir>] [--check]",
      "",
      "--source  Rea editor checkout (default: VIZZY_SOURCE or " + DEFAULT_SOURCE + ")",
      "--check   only verify the vendored tree hash recorded in UPSTREAM.md",
      "",
    ].join("\n"),
  );
}

function assertDirectory(directory, label) {
  if (!fs.existsSync(directory) || !fs.statSync(directory).isDirectory()) {
    throw new Error(`${label} is not a directory: ${directory}`);
  }
}

/** Refuse to write anywhere but <repo>/desktop-electron/vizzy. */
function assertTarget(target) {
  const parent = path.basename(path.dirname(target));
  if (path.basename(target) !== "vizzy" || parent !== "desktop-electron") {
    throw new Error(`Refusing to write to an unexpected target: ${target}`);
  }
}

function readText(file) {
  return fs.readFileSync(file, "utf8");
}

/**
 * Replace one anchored block. The anchor is written with LF; Rea files are
 * CRLF, so the CRLF form is tried too and the file's own endings are preserved.
 */
function replaceOnce(file, anchor, replacement, label) {
  const text = readText(file);
  const variants = [anchor, anchor.replaceAll("\n", "\r\n")];
  for (const variant of variants) {
    const count = text.split(variant).length - 1;
    if (count === 1) {
      const replacementText = replacement.replaceAll(
        "\n",
        variant.includes("\r\n") ? "\r\n" : "\n",
      );
      // Function form: the replacement contains `${...}` and `$` is special.
      fs.writeFileSync(file, text.replace(variant, () => replacementText));
      return;
    }
    if (count > 1) throw new Error(`${label}: anchor matched ${count} times in ${file}`);
  }
  throw new Error(`${label}: anchor not found in ${file}. Rea changed; update the patch set.`);
}

function copyTree(source, target) {
  fs.cpSync(source, target, { recursive: true, force: true });
}

/**
 * Move Camxora-owned source folders out of `vizzy/src` before the wipe.
 *
 * The temporary directory sits inside `vizzy/` so the move is a same-volume
 * rename. The caller must restore it even when a later step throws.
 */
function preserveOwnedSource(target) {
  const preservedRoot = path.join(
    target,
    `.sync-preserve-${process.pid}-${Date.now().toString(36)}`,
  );
  const entries = [];
  for (const relative of PRESERVED_SRC) {
    const source = path.join(target, "src", relative);
    if (!fs.existsSync(source)) continue;
    const destination = path.join(preservedRoot, relative);
    fs.mkdirSync(path.dirname(destination), { recursive: true });
    fs.renameSync(source, destination);
    entries.push(relative);
  }
  return { preservedRoot, entries };
}

/** Put the preserved folders back and remove the temporary directory. */
function restoreOwnedSource(target, preserved) {
  if (!preserved) return;
  const { preservedRoot, entries } = preserved;
  for (const relative of entries) {
    const from = path.join(preservedRoot, relative);
    if (!fs.existsSync(from)) continue;
    const to = path.join(target, "src", relative);
    fs.rmSync(to, { recursive: true, force: true });
    fs.mkdirSync(path.dirname(to), { recursive: true });
    fs.renameSync(from, to);
  }
  fs.rmSync(preservedRoot, { recursive: true, force: true });
}

/**
 * Text stays LF in the vendored tree.
 *
 * The repository sets `core.autocrlf=true`, which would otherwise rewrite the
 * vendored bytes on checkout and invalidate the tree hash in UPSTREAM.md.
 * `vizzy/.gitattributes` sets `* -text` so git stores exactly these bytes.
 */
const TEXT_EXTENSIONS = new Set([
  ".ts",
  ".tsx",
  ".js",
  ".mjs",
  ".cjs",
  ".json",
  ".css",
  ".html",
  ".md",
  ".txt",
  ".fnt",
  ".obj",
  ".svg",
  ".map",
]);

function normaliseLineEndings(directory) {
  for (const relative of walk(directory)) {
    // Camxora-owned AI sources are preserved byte-for-byte; normalising them
    // rewrote existing files on every sync for no hash benefit.
    if (relative.split(path.sep).join("/").startsWith("ai/")) continue;
    if (!TEXT_EXTENSIONS.has(path.extname(relative).toLowerCase())) continue;
    const full = path.join(directory, relative);
    const text = fs.readFileSync(full, "utf8");
    if (!text.includes("\r")) continue;
    fs.writeFileSync(full, text.replace(/\r\n/g, "\n").replace(/\r/g, "\n"));
  }
}

const GITATTRIBUTES = [
  "# Vendored Rea/Vizzy tree: git must not rewrite these bytes.",
  "# The repository uses core.autocrlf=true and UPSTREAM.md records a tree hash,",
  "# so line endings are fixed to LF by scripts/sync-vizzy.mjs.",
  "* -text",
  "",
].join("\n");

function walk(directory, base = directory) {
  const entries = [];
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) entries.push(...walk(full, base));
    else if (entry.isFile()) entries.push(path.relative(base, full));
  }
  return entries;
}

/**
 * Files that never belong to the vendored hash.
 *
 * `src/ai/**` is Camxora-owned, so editing AI code must not make the upstream
 * parity check fail. `--check` verifies the upstream tree plus the base patches
 * only.
 */
const HASH_EXCLUDE = new Set(["UPSTREAM.md", "patches/main-ai-host.ts"]);
const HASH_EXCLUDE_PREFIXES = ["node_modules/", "src/ai/"];

/** Stable content hash of a directory (sorted relative paths + bytes). */
function hashTree(directory) {
  const hash = crypto.createHash("sha256");
  for (const relative of walk(directory).sort()) {
    const posix = relative.split(path.sep).join("/");
    if (
      HASH_EXCLUDE.has(posix) ||
      HASH_EXCLUDE_PREFIXES.some((prefix) => posix.startsWith(prefix))
    ) {
      continue;
    }
    hash.update(posix);
    hash.update("\0");
    hash.update(fs.readFileSync(path.join(directory, relative)));
    hash.update("\0");
  }
  return hash.digest("hex");
}

function readRecordedHash(upstreamFile) {
  if (!fs.existsSync(upstreamFile)) return null;
  const match = readText(upstreamFile).match(/^Vendored tree sha256:\s*`([0-9a-f]{64})`/m);
  return match ? match[1] : null;
}

function writeGeneratedPackageJson(sourcePackage, target) {
  const source = JSON.parse(readText(sourcePackage));
  const generated = {
    name: "camxora-vizzy",
    private: true,
    version: source.version,
    description: "Camxora Desktop — vendored Rea/Vizzy editor. Generated by scripts/sync-vizzy.mjs.",
    type: "module",
    scripts: {
      dev: "vite",
      build: "vite build",
      preview: "vite preview",
    },
    dependencies: source.dependencies,
    devDependencies: source.devDependencies,
  };
  fs.writeFileSync(target, `${JSON.stringify(generated, null, 2)}\n`);
}

const VITE_CONFIG = `import { defineConfig } from "vite";

/**
 * Generated by scripts/sync-vizzy.mjs — edit the script, not this file.
 *
 * - \`base: "./"\` is the relative base the camxora-vizzy:// host was verified
 *   with (HOST-SPIKE.md §5.1).
 * - The bundle is a sibling of the app bundle (desktop-electron/vizzy-dist) so
 *   the main process can serve it from the custom protocol.
 * - COOP/COEP are delivered by the protocol handler, not by a dev server, and
 *   Rea's service worker is not shipped.
 */
export default defineConfig({
  base: "./",
  build: {
    target: "es2022",
    sourcemap: true,
    outDir: "../vizzy-dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 16384,
  },
  // The vendored tree sits inside desktop-electron/, whose postcss.config.js is
  // the Camxora app's Tailwind pipeline. Rea ships plain CSS and no PostCSS
  // config of its own, so an empty inline config keeps this build independent of
  // the parent directory.
  css: { postcss: {} },
  optimizeDeps: { exclude: ["@ffmpeg/ffmpeg", "@ffmpeg/util"] },
});
`;

function sync(sourceRoot) {
  assertDirectory(sourceRoot, "Rea source");
  const sourceMain = path.join(sourceRoot, "src", "main.ts");
  const sourceIndex = path.join(sourceRoot, "index.html");
  if (!fs.existsSync(sourceMain) || !fs.existsSync(sourceIndex)) {
    throw new Error(`Not a Rea editor checkout (src/main.ts + index.html missing): ${sourceRoot}`);
  }

  const target = path.join(appRoot, "vizzy");
  assertTarget(target);
  fs.mkdirSync(target, { recursive: true });

  // Wipe only the generated parts; patches/ and src/ai stay.
  let preserved = null;
  try {
    preserved = preserveOwnedSource(target);
    for (const relative of ["src", "public"]) {
      const full = path.join(target, relative);
      if (fs.existsSync(full)) fs.rmSync(full, { recursive: true, force: true });
    }

    for (const file of ROOT_FILES) {
      const source = path.join(sourceRoot, file);
      if (!fs.existsSync(source)) throw new Error(`Missing upstream file: ${source}`);
      fs.copyFileSync(source, path.join(target, file));
    }
    copyTree(path.join(sourceRoot, "src"), path.join(target, "src"));

    // An upstream folder with the same name must never shadow Camxora code.
    for (const relative of PRESERVED_SRC) {
      fs.rmSync(path.join(target, "src", relative), { recursive: true, force: true });
    }
    restoreOwnedSource(target, preserved);
  } finally {
    // If a copy failed before the normal restore, put the owned code back.
    restoreOwnedSource(target, preserved);
  }

  const publicTarget = path.join(target, "public");
  fs.mkdirSync(publicTarget, { recursive: true });
  for (const directory of PUBLIC_DIRS) {
    const source = path.join(sourceRoot, "public", directory);
    if (!fs.existsSync(source)) continue;
    copyTree(source, path.join(publicTarget, directory));
  }
  for (const file of PUBLIC_FILES) {
    const source = path.join(sourceRoot, "public", file);
    if (fs.existsSync(source)) fs.copyFileSync(source, path.join(publicTarget, file));
  }

  // Deterministic bytes before anything is hashed or patched.
  normaliseLineEndings(path.join(target, "src"));
  normaliseLineEndings(publicTarget);
  for (const file of ROOT_FILES) {
    const full = path.join(target, file);
    const text = readText(full);
    if (text.includes("\r")) fs.writeFileSync(full, text.replace(/\r\n/g, "\n"));
  }
  fs.writeFileSync(path.join(target, ".gitattributes"), GITATTRIBUTES);

  // Patch 1: one entry module, editor first, host adapter second.
  replaceOnce(
    path.join(target, "index.html"),
    '<script type="module" src="/src/main.ts"></script>',
    '<script type="module" src="/src/host/boot.ts"></script>',
    "index.html entry",
  );

  // Patch 2: the editor's own Save goes through the native project store when
  // the desktop bridge is present. The browser fallback below stays untouched.
  const hostDirectory = path.join(target, "src", "host");
  fs.mkdirSync(hostDirectory, { recursive: true });
  for (const file of ["bridge.ts", "host-adapter.ts", "boot.ts"]) {
    const source = path.join(target, "patches", file);
    if (!fs.existsSync(source)) throw new Error(`Missing patch file: ${source}`);
    fs.copyFileSync(source, path.join(hostDirectory, file));
  }

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "async function saveProjectLocally(): Promise<void> {",
      "  const snapshot = serializeProject(project);",
      "  const thumbnail = captureProjectThumbnail();",
    ].join("\n"),
    [
      "async function saveProjectLocally(): Promise<void> {",
      "  const snapshot = serializeProject(project);",
      "  const thumbnail = captureProjectThumbnail();",
      "  // CAMXORA-PATCH (scripts/sync-vizzy.mjs): when the hosted desktop build",
      "  // injects window.camxoraVizzy, Save is owned by the native project store.",
      "  // The IndexedDB path below remains the browser fallback.",
      "  const vizzyHost = (",
      "    window as unknown as {",
      "      camxoraVizzy?: {",
      "        saveProject(name: string, json: string): Promise<{ path?: string } | null>;",
      "      };",
      "    }",
      "  ).camxoraVizzy;",
      "  if (vizzyHost) {",
      "    try {",
      "      const saved = await vizzyHost.saveProject(project.name, JSON.stringify(snapshot));",
      "      if (saved) {",
      "        $(\"#save-state\").textContent = `Saved ${new Date().toLocaleTimeString([], {",
      '          hour: "2-digit",',
      '          minute: "2-digit",',
      "        })}`;",
      "        setStatus(",
      '          `Saved "${project.name}" - ${project.nodes.length} items, ${project.layers.length} layers.`,',
      "        );",
      "        return;",
      "      }",
      "    } catch {",
      "      // Fall through to the local store so a host failure still keeps work.",
      "    }",
      "  }",
    ].join("\n"),
    "main.ts native save",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    "let exporting = false;",
    [
      "let exporting = false;",
      "// CAMXORA-PATCH (scripts/sync-vizzy.mjs): when the shell drives an export,",
      "// runExport() reports progress and checks the host's cancel flag here.",
      "let camxoraExportHooks: {",
      "  progress(done: number, total: number, stage: string): void;",
      "  cancelled(): boolean;",
      "} | null = null;",
    ].join("\n"),
    "main.ts export hooks",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    "      shouldCancel: () => progress.isCancelled(),",
    [
      "      shouldCancel: () =>",
      "        progress.isCancelled() || camxoraExportHooks?.cancelled() === true,",
    ].join("\n"),
    "main.ts export cancel",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "        progress.update(done, total, stage);",
      "      },",
    ].join("\n"),
    [
      "        progress.update(done, total, stage);",
      "        // CAMXORA-PATCH: stream progress to the desktop shell.",
      "        camxoraExportHooks?.progress(done, total, stage);",
      "      },",
    ].join("\n"),
    "main.ts export progress",
  );

  // Patch 5: the host-driven export runner. Reuses runExport() and the editor's
  // own encoders; chunks go straight to the host at absolute offsets.
  replaceOnce(
    path.join(target, "src", "main.ts"),
    "// This module owns the WebGL renderer, the editor DOM and the rAF loop. Vite's",
    [
      "/* CAMXORA-PATCH (scripts/sync-vizzy.mjs): host-driven native export.",
      " *",
      " * The shell owns the job, the destination file and cancellation. This block",
      " * calls the editor's own runExport() with a SaveFileHandle whose write()",
      " * forwards encoded chunks to the desktop process (structured clone, never",
      " * base64), reports progress through the bridge, and reports a terminal state",
      " * exactly once. The in-page export dialog above is unchanged and still works",
      " * as the browser fallback.",
      " */",
      "{",
      "  interface HostExportSettings {",
      "    width: number;",
      "    height: number;",
      "    fps: number;",
      "    format: \"mp4\" | \"webm\";",
      "    codec: \"h264\" | \"vp8\" | \"vp9\";",
      "    bitrate: number;",
      "    crf: number;",
      "    engine?: \"wasm\" | \"webcodecs\";",
      "    start: number;",
      "    end: number;",
      "  }",
      "  interface HostExportCommand {",
      "    v: 1;",
      "    type: string;",
      "    jobId?: string;",
      "    settings?: HostExportSettings;",
      "  }",
      "  interface HostExportBridge {",
      "    exportChunk(jobId: string, position: number, data: Uint8Array): Promise<{ bytes: number }>;",
      "    exportProgress(payload: {",
      "      jobId: string;",
      "      done: number;",
      "      total: number;",
      "      stage: string;",
      "    }): void;",
      "    exportFinished(payload: {",
      "      jobId: string;",
      "      ok: boolean;",
      "      cancelled: boolean;",
      "      frames: number;",
      "      error?: string;",
      "    }): void;",
      "    onCommand(handler: (command: HostExportCommand) => void): () => void;",
      "  }",
      "",
      "  const exportHost = (window as unknown as { camxoraVizzy?: HostExportBridge }).camxoraVizzy;",
      "  if (exportHost && typeof exportHost.onCommand === \"function\") {",
      "    let activeJobId: string | null = null;",
      "    let cancelRequested = false;",
      "",
      "    const isAbort = (reason: unknown): boolean =>",
      "      (reason instanceof DOMException && reason.name === \"AbortError\") ||",
      "      (reason instanceof Error && /cancel/i.test(reason.message)) ||",
      "      (typeof reason === \"string\" && /cancel/i.test(reason));",
      "",
      "    exportHost.onCommand((command) => {",
      "      if (command.type === \"export-cancel\") {",
      "        if (command.jobId && command.jobId === activeJobId) cancelRequested = true;",
      "        return;",
      "      }",
      "      if (command.type !== \"export-run\" || !command.jobId || !command.settings) return;",
      "      if (activeJobId) return;",
      "",
      "      const jobId = command.jobId;",
      "      const request = command.settings;",
      "      const format = request.format === \"webm\" ? \"webm\" : \"mp4\";",
      "      const codec: ExportCodec =",
      "        format === \"mp4\" ? \"h264\" : request.codec === \"vp8\" ? \"vp8\" : \"vp9\";",
      "      const settings: ExportSettings = {",
      "        ...defaultExportSettings(),",
      "        width: request.width,",
      "        height: request.height,",
      "        fps: request.fps,",
      "        start: request.start,",
      "        end: request.end,",
      "        codec,",
      "        bitrate: request.bitrate,",
      "        crf: request.crf,",
      "        // Honour the requested encoder. WebCodecs supports AVC/MP4 as well",
      "        // as VP8/VP9/WebM; the export dialog's choice must not be ignored.",
      "        engine:",
      "          request.engine === \"webcodecs\" && WebCodecsExporter.available()",
      "            ? \"webcodecs\"",
      "            : \"wasm\",",
      "      };",
      "      let framesTotal = Math.max(",
      "        1,",
      "        Math.round(Math.max(0.1, settings.end - settings.start) * Math.max(1, Math.round(settings.fps))),",
      "      );",
      "",
      "      activeJobId = jobId;",
      "      cancelRequested = false;",
      "      let reported = false;",
      "      let renderedFrames = 0;",
      "",
      "      const report = (payload: {",
      "        ok: boolean;",
      "        cancelled: boolean;",
      "        frames: number;",
      "        error?: string;",
      "      }): void => {",
      "        if (reported) return;",
      "        reported = true;",
      "        activeJobId = null;",
      "        camxoraExportHooks = null;",
      "        exportHost.exportFinished({ jobId, ...payload });",
      "      };",
      "",
      "      const handle: SaveFileHandle = {",
      "        name: `${jobId}.${format}`,",
      "        async createWritable() {",
      "          return {",
      "            async write(data) {",
      "              if (data && typeof data === \"object\" && \"type\" in data && data.type === \"write\") {",
      "                await exportHost.exportChunk(jobId, data.position, data.data);",
      "                return;",
      "              }",
      "              // Blob fallback (non-streaming wasm ladder): slice it so no IPC",
      "              // message ever carries the whole video.",
      "              const bytes = new Uint8Array(await (data as Blob).arrayBuffer());",
      "              const size = 4 * 1024 * 1024;",
      "              for (let offset = 0; offset < bytes.byteLength; offset += size) {",
      "                await exportHost.exportChunk(",
      "                  jobId,",
      "                  offset,",
      "                  bytes.subarray(offset, Math.min(bytes.byteLength, offset + size)),",
      "                );",
      "              }",
      "            },",
      "            async close() {",
      "              report({ ok: true, cancelled: false, frames: Math.max(renderedFrames, framesTotal) });",
      "            },",
      "            async abort(reason) {",
      "              report({",
      "                ok: false,",
      "                cancelled: cancelRequested || isAbort(reason),",
      "                frames: renderedFrames,",
      "                error:",
      "                  reason instanceof Error",
      "                    ? reason.message",
      "                    : String(reason ?? \"Export aborted\"),",
      "              });",
      "            },",
      "          };",
      "        },",
      "      };",
      "",
      "      camxoraExportHooks = {",
      "        progress(done: number, total: number, stage: string) {",
      "          renderedFrames = Math.max(renderedFrames, done);",
      "          if (total > 0) framesTotal = total;",
      "          exportHost.exportProgress({ jobId, done, total, stage });",
      "        },",
      "        cancelled: () => cancelRequested,",
      "      };",
      "",
      "      void (async () => {",
      "        try {",
      "          await runExport(settings, handle);",
      "        } finally {",
      "          if (!reported) {",
      "            report({",
      "              ok: false,",
      "              cancelled: cancelRequested,",
      "              frames: renderedFrames,",
      "              error: cancelRequested",
      "                ? \"The export was cancelled.\"",
      "                : \"The exporter finished without writing a file.\",",
      "            });",
      "          }",
      "          if (activeJobId === jobId) activeJobId = null;",
      "          camxoraExportHooks = null;",
      "        }",
      "      })();",
      "    });",
      "  }",
      "}",
      "",
      "// This module owns the WebGL renderer, the editor DOM and the rAF loop. Vite's",
    ].join("\n"),
    "main.ts host export",
  );

  // AI command host: the editor closures are exposed to src/ai/commands.ts.
  replaceOnce(
    path.join(target, "src", "main.ts"),
    'import { hydrateIcons, icon, type IconName } from "./ui/icons";',
    [
      'import { hydrateIcons, icon, type IconName } from "./ui/icons";',
      'import { installCommandHost } from "./ai/commands";',
    ].join("\n"),
    "main.ts AI command import",
  );

  // Let the AI command path delete a layer without a blocking window.confirm.
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "function deleteLayer(layer: { id: string; name: string; nodeIds: string[] }): void {",
      "  const target = project.layers.find((entry) => entry.id === layer.id);",
      "  if (!target) return;",
      '  if (!window.confirm(`Delete "${target.name}" and its ${target.nodeIds.length} item(s)?`)) return;',
    ].join("\n"),
    [
      "function deleteLayer(",
      "  layer: { id: string; name: string; nodeIds: string[] },",
      "  options: { confirm?: boolean } = {},",
      "): void {",
      "  const target = project.layers.find((entry) => entry.id === layer.id);",
      "  if (!target) return;",
      "  if (",
      "    options.confirm !== false &&",
      '    !window.confirm(`Delete "${target.name}" and its ${target.nodeIds.length} item(s)?`)',
      "  ) {",
      "    return;",
      "  }",
    ].join("\n"),
    "main.ts AI layer delete",
  );

  const aiHostPatch = path.join(target, "patches", "main-ai-host.ts");
  if (!fs.existsSync(aiHostPatch)) {
    throw new Error(`Missing patch file: ${aiHostPatch}`);
  }
  replaceOnce(
    path.join(target, "src", "main.ts"),
    ["  editorLogText: logTextFor,", "});"].join("\n"),
    [
      "  editorLogText: logTextFor,",
      "});",
      "",
      readText(aiHostPatch).replace(/\r\n/g, "\n").trimEnd(),
    ].join("\n"),
    "main.ts AI command host",
  );

  // Patch set for Camxora's parity and performance fixes. Each anchor is
  // matched against the pristine Rea file; a Rea change fails the sync loudly.
  replaceOnce(
    path.join(target, "src", "audio", "spectrum.ts"),
    [
      "    if (!this.threaded) return;",
      "    while (this.busy) {",
      "      await new Promise((resolve) => setTimeout(resolve, 1));",
      "    }",
      "    this.busy = true;",
      "    try {",
      "      const result = await this.threaded.transform(this.samples.slice(), this.fftSize);",
      "      this.bins.set(result.magnitudes);",
      "      this.lastMs = result.elapsedMs;",
      "      this.mapBands(dt);",
      "    } catch (error) {",
      '      this.degrade("threads", String(error));',
      "      const result = this.sequential.transform(this.samples, this.fftSize);",
      "      this.bins.set(result.magnitudes);",
      "      this.lastMs = result.elapsedMs;",
      "      this.mapBands(dt);",
      "    } finally {",
      "      this.busy = false;",
      "    }",
    ].join("\n"),
    [
      "    if (!this.threaded) return;",
      "    // Export is not real time. A worker round-trip measured ~34 ms per frame",
      "    // here, while the same 2048-point transform runs in ~0.2 ms in-process, so",
      "    // run it on the calling thread and never stall the export loop on",
      "    // postMessage latency. Preview keeps the threaded tier above.",
      "    const result = this.sequential.transform(this.samples, this.fftSize);",
      "    this.bins.set(result.magnitudes);",
      "    this.lastMs = result.elapsedMs;",
      "    this.mapBands(dt);",
    ].join("\n"),
    "spectrum export fft",
  );

  replaceOnce(
    path.join(target, "src", "export", "webcodecs-exporter.ts"),
    ["        keyFrameInterval: 2,", "      });"].join("\n"),
    [
      "        keyFrameInterval: 2,",
      "        // Hardware encoders are idle by default (prefer-hardware measured",
      "        // 2.3x faster here); Chromium falls back when it cannot honour it.",
      '        hardwareAcceleration: "prefer-hardware",',
      "      });",
    ].join("\n"),
    "webcodecs hardware encoder",
  );

  replaceOnce(
    path.join(target, "src", "export", "webcodecs-exporter.ts"),
    [
      "      for (let frame = 0; frame < total; frame += 1) {",
      "        if (options.shouldCancel?.()) {",
      '          throw new DOMException("Export cancelled", "AbortError");',
      "        }",
      "        const time = (start + frame / options.fps) % Math.max(0.001, project.duration);",
      "        await options.beforeFrame?.(time);",
      "        renderer.render(time);",
      "        await video.add(frame / options.fps, 1 / options.fps);",
      '        options.onProgress(frame + 1, total, "encoding frames");',
      "      }",
    ].join("\n"),
    [
      "      let tickMs = 0;",
      "      let drawMs = 0;",
      "      let encodeMs = 0;",
      "      for (let frame = 0; frame < total; frame += 1) {",
      "        if (options.shouldCancel?.()) {",
      '          throw new DOMException("Export cancelled", "AbortError");',
      "        }",
      "        const time = (start + frame / options.fps) % Math.max(0.001, project.duration);",
      "        const beforeTick = performance.now();",
      "        await options.beforeFrame?.(time);",
      "        const beforeDraw = performance.now();",
      "        renderer.render(time);",
      "        const beforeEncode = performance.now();",
      "        await video.add(frame / options.fps, 1 / options.fps);",
      "        const afterEncode = performance.now();",
      "        tickMs += beforeDraw - beforeTick;",
      "        drawMs += beforeEncode - beforeDraw;",
      "        encodeMs += afterEncode - beforeEncode;",
      '        options.onProgress(frame + 1, total, "encoding frames");',
      "      }",
      '      console.warn(',
      '        "vizzy export profile",',
      "        JSON.stringify({",
      '          engine: "webcodecs",',
      "          frames: total,",
      "          tickMs: Math.round(tickMs / total),",
      "          drawMs: Math.round(drawMs / total),",
      "          encodeMs: Math.round(encodeMs / total),",
      "        }),",
      "      );",
    ].join("\n"),
    "webcodecs export profile",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "function newProject(): void {",
      '  if (!window.confirm("Start a new project? Unsaved changes will be lost.")) return;',
    ].join("\n"),
    [
      "function newProject(force = false): void {",
      '  if (!force && !window.confirm("Start a new project? Unsaved changes will be lost.")) return;',
    ].join("\n"),
    "main.ts new project force",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    "  editorOpenExportDialog: openExportDialog,",
    [
      "  editorOpenExportDialog: openExportDialog,",
      "  editorNewProject: (force = false) => newProject(force),",
    ].join("\n"),
    "main.ts new project hook",
  );

  replaceOnce(
    path.join(target, "src", "ui", "inspector.ts"),
    [
      "      if (row.impact) {",
      "        range.append(",
      '          makeInput(row.impact.from, "from", "from"),',
      '          makeInput(row.impact.to, "to", "to"),',
      "        );",
      "      } else {",
    ].join("\n"),
    [
      "      if (row.impact) {",
      "        const readout = document.createElement(\"span\");",
      '        readout.className = "value";',
      "        readout.textContent = `${axis} ${trimNumber(row.impact.from)} -> ${trimNumber(row.impact.to)}`;",
      "        range.append(",
      "          readout,",
      '          makeInput(row.impact.from, "from", "from"),',
      '          makeInput(row.impact.to, "to", "to"),',
      "        );",
      "      } else {",
    ].join("\n"),
    "inspector audio-impact readout",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    ['    ["1080x1350", "1080x1350 (Portrait)"],', "  ];"].join("\n"),
    [
      '    ["1080x1350", "1080x1350 (Portrait)"],',
      '    ["1080x2160", "1080x2160 (1:2)"],',
      "  ];",
    ].join("\n"),
    "main.ts 1:2 export preset",
  );

  replaceOnce(
    path.join(target, "src", "renderer", "renderer.ts"),
    "  private fullResolution = false;",
    [
      "  private fullResolution = false;",
      "  /** Explicit framebuffer while an export owns the renderer. */",
      "  private exportSize: { width: number; height: number } | null = null;",
    ].join("\n"),
    "renderer export size field",
  );

  replaceOnce(
    path.join(target, "src", "renderer", "renderer.ts"),
    ["  resize(): void {", "    const parent = this.canvas.parentElement;"].join("\n"),
    [
      "  resize(): void {",
      "    // During an export the renderer owns an explicit framebuffer size. A shell",
      "    // panel resize must not shrink it mid-render or frames use the wrong stride.",
      "    if (this.exportSize) {",
      "      this.renderer.setPixelRatio(1);",
      "      this.renderer.setSize(this.exportSize.width, this.exportSize.height, false);",
      "      return;",
      "    }",
      "",
      "    const parent = this.canvas.parentElement;",
    ].join("\n"),
    "renderer export size resize guard",
  );

  replaceOnce(
    path.join(target, "src", "renderer", "renderer.ts"),
    [
      "  setExportSize(width: number, height: number): () => void {",
      "    const previousRatio = this.renderer.getPixelRatio();",
      "    this.renderer.setPixelRatio(1);",
      "    this.renderer.setSize(width, height, false);",
      "    return () => {",
      "      this.renderer.setPixelRatio(previousRatio);",
    ].join("\n"),
    [
      "  setExportSize(width: number, height: number): () => void {",
      "    const previousRatio = this.renderer.getPixelRatio();",
      "    this.exportSize = { width, height };",
      "    this.renderer.setPixelRatio(1);",
      "    this.renderer.setSize(width, height, false);",
      "    return () => {",
      "      this.exportSize = null;",
      "      this.renderer.setPixelRatio(previousRatio);",
    ].join("\n"),
    "renderer export size setter",
  );

  replaceOnce(
    path.join(target, "src", "renderer", "post-processing.ts"),
    [
      "          // Alpha is carried through the chain so a layer's result can be",
      "          // composited over the frame beneath it.",
      "          transparent: true,",
      "        });",
    ].join("\n"),
    [
      "          // Alpha is carried through the chain so a layer's result can be",
      "          // composited over the frame beneath it.",
      "          transparent: true,",
      "          // The reference builds every effect material through",
      "          // `getBlendingParams()`: CustomBlending with src ONE and dst",
      "          // ONE_MINUS_SRC_ALPHA (ONE/ONE for a perspective layer). A pass may",
      "          // output alpha 0 and still contribute RGB; NormalBlending",
      "          // multiplied that RGB away, which cost `abnormal` 81.06 -> 45.24.",
      "          blending: THREE.CustomBlending,",
      "          blendEquation: THREE.AddEquation,",
      "          blendSrc: THREE.OneFactor,",
      "          blendDst: THREE.OneMinusSrcAlphaFactor,",
      "        });",
    ].join("\n"),
    "post-processing effect material premultiplied blending",
  );

  // Particles (description mode): the reference adds the audio impact to
  // `cumMult` once per rendered frame, so a 30 fps render accumulated half the
  // motion of the 60 Hz preview and the exported field diverged from what the
  // user saw. One unit = one 60 Hz frame keeps the 60 Hz result identical.
  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "  private cumMult = 0;",
      "  private previous: Float32Array | null = null;",
    ].join("\n"),
    [
      "  private cumMult = 0;",
      "  private previous: Float32Array | null = null;",
      "  /**",
      "   * Wall time of the previous `sync`. The reference adds the band impact to",
      "   * `cumMult` once per rendered frame, so a frame-rate change changed the",
      "   * particle speed: a 30 fps export accumulated half the audio-driven motion of",
      "   * the 60 Hz preview. Scaling the add by `delta * 60` keeps the 60 Hz result",
      "   * identical while making any other rate accumulate per second.",
      "   */",
      "  private lastSyncTime: number | null = null;",
    ].join("\n"),
    "nodes.ts particle frame-rate clock field",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "    // a plain world transform (−500 on z in the export).",
      "    this.group.scale.set(",
    ].join("\n"),
    [
      "    // a plain world transform (−500 on z in the export).",
      "    const deltaSeconds =",
      "      this.lastSyncTime === null",
      "        ? 1 / 60",
      "        : Math.min(0.25, Math.max(0, time - this.lastSyncTime));",
      "    this.lastSyncTime = time;",
      "    // One unit = one 60 Hz frame, so the 60 Hz preview matches the shipped",
      "    // per-frame behaviour exactly and a 30 fps export advances twice per frame.",
      "    const frameScale = deltaSeconds * 60;",
      "    this.group.scale.set(",
    ].join("\n"),
    "nodes.ts particle frame-rate clock",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "      if (this.previous && this.previous.length === raw.length) {",
      "        for (let i = 0; i < raw.length; i += 1) {",
      "          smoothed[i] = this.previous[i] + (raw[i] - this.previous[i]) * this.smoothingTimeConstant;",
      "        }",
      "      } else {",
    ].join("\n"),
    [
      "      if (this.previous && this.previous.length === raw.length) {",
      "        // An exponential smoother advances once per frame in the reference. Use",
      "        // the per-second equivalent so a lower frame rate does not lag behind.",
      "        const constant = Math.min(0.999, Math.max(0, this.smoothingTimeConstant));",
      "        const smoothing = 1 - Math.pow(1 - constant, frameScale);",
      "        for (let i = 0; i < raw.length; i += 1) {",
      "          smoothed[i] = this.previous[i] + (raw[i] - this.previous[i]) * smoothing;",
      "        }",
      "      } else {",
    ].join("\n"),
    "nodes.ts particle impact smoothing per second",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    "    this.cumMult += impact;\n",
    "    this.cumMult += impact * frameScale;\n",
    "nodes.ts particle impact accumulation per second",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    "      this.cumMult += impact * reaction;\n",
    "      this.cumMult += impact * reaction * frameScale;\n",
    "nodes.ts particle speed reaction per second",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "    if (this.state.length < this.maxNrLines && Math.random() < this.frequency / 100) {",
      "      this.spawn();",
      "    }",
    ].join("\n"),
    [
      "    // The reference rolls the spawn once per rendered frame, so a 30 fps export",
      "    // spawned roughly half as often as the 60 Hz preview. One unit is a 60 Hz",
      "    // frame, so this is the same probability per second at any frame rate.",
      "    const spawnSteps = delta > 0 ? delta * 60 : 1;",
      "    const spawnChance = 1 - Math.pow(",
      "      1 - Math.min(0.99, Math.max(0, this.frequency / 100)),",
      "      spawnSteps,",
      "    );",
      "    if (this.state.length < this.maxNrLines && Math.random() < spawnChance) {",
      "      this.spawn();",
      "    }",
    ].join("\n"),
    "nodes.ts particle-lines spawn per second",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "  const useReference =",
      '    settings.engine === "wasm" &&',
      '    settings.codec === "h264" &&',
      "    ReferenceWasmExporter.supported();",
      "  const forcedWebCodecs =",
      '    settings.engine === "wasm" &&',
      "    !useReference &&",
      "    totalFrames > 2400 &&",
      "    WebCodecsExporter.available();",
    ].join("\n"),
    [
      "  // CAMXORA: a long render is unattended; WebCodecs is ~4x faster than the",
      "  // reference wasm encoder. Prefer it for long exports even when that encoder",
      "  // is available, so a template saved with the wasm engine cannot turn a",
      "  // 10-track pipeline into a multi-hour job.",
      "  const forcedWebCodecs =",
      '    settings.engine === "wasm" &&',
      "    totalFrames > 2400 &&",
      "    WebCodecsExporter.available();",
      "  const useReference =",
      "    !forcedWebCodecs &&",
      '    settings.engine === "wasm" &&',
      '    settings.codec === "h264" &&',
      "    ReferenceWasmExporter.supported();",
    ].join("\n"),
    "main.ts prefer WebCodecs for long exports",
  );

  // Spectrum transform controls: all spectra render through the Canvas2D path
  // renderer, so its transform inputs must come from the inspector controllers
  // (Scale multiplier / Scale / X / Y / Width / Height) instead of only the
  // imported reference fields. The controller percent is the reference factor
  // x100, matching the reference exports and the path renderer 1:1.
  replaceOnce(
    path.join(target, "src", "domain", "reference-scale.ts"),
    [
      " * Conversion between the reference's `scaleMultiplier` and ours.",
      " *",
      " * The reference draws the spectrum's ring at `curRad = 120` px of its own render",
      " * canvas and scales the whole item by `scaleMultiplier`. Its 1280x720 snapshot",
      " * shows a 178 px ring, so the reference's factor there is 2.225:",
      " *",
      " *   178 px / (120 px * 720/1080) = 2.225",
      " *",
      " * Our spectrum is drawn in a calibrated plane, where that same 178 px ring needs",
      " * a scaleMultiplier of 102 (percent). So one reference factor equals",
      " * `OUR_SCALE_AT_SNAPSHOT / REFERENCE_SCALE_AT_SNAPSHOT` of ours.",
      " *",
      " * Keeping this as an explicit conversion means the reference's own numbers -",
      " * including an audio-impact automation's `minValue`/`maxValue` - can be imported",
      " * unchanged instead of being rewritten by hand.",
    ].join("\n"),
    [
      " * Conversion between the reference's `scaleMultiplier` and the editor's percent",
      " * controller. The path renderer draws the reference item 1:1, so the controller",
      " * stores the reference factor x100 (1.75x = 175%). The old shader-calibrated",
      " * conversion is kept only to migrate studio-project v1 saves.",
    ].join("\n"),
    "reference-scale header",
  );

  replaceOnce(
    path.join(target, "src", "domain", "reference-scale.ts"),
    [
      "export const REFERENCE_SCALE_AT_SNAPSHOT = 2.225;",
      "export const OUR_SCALE_AT_SNAPSHOT = 103;",
      "",
      "export function scaleMultiplierFromReference(value: number): number {",
      "  return (value * OUR_SCALE_AT_SNAPSHOT) / REFERENCE_SCALE_AT_SNAPSHOT;",
      "}",
      "",
      "export function scaleMultiplierToReference(value: number): number {",
      "  return (value * REFERENCE_SCALE_AT_SNAPSHOT) / OUR_SCALE_AT_SNAPSHOT;",
      "}",
    ].join("\n"),
    [
      "// The path renderer draws the reference item 1:1, so the controller stores",
      "// the reference factor x100 (1.75x = 175%). The shader-era calibration is",
      "// kept only to migrate studio-project v1 saves.",
      "export const REFERENCE_SCALE_AT_SNAPSHOT = 1;",
      "export const OUR_SCALE_AT_SNAPSHOT = 100;",
      "const LEGACY_OUR_SCALE_AT_SNAPSHOT = 103;",
      "const LEGACY_REFERENCE_SCALE_AT_SNAPSHOT = 2.225;",
      "",
      "export function scaleMultiplierFromReference(value: number): number {",
      "  return value * OUR_SCALE_AT_SNAPSHOT;",
      "}",
      "",
      "export function scaleMultiplierToReference(value: number): number {",
      "  return value / OUR_SCALE_AT_SNAPSHOT;",
      "}",
      "",
      "/** Convert an old shader-calibrated controller value to the current percent. */",
      "export function migrateLegacyScaleMultiplier(value: number): number {",
      "  const legacyUnitsPerReference =",
      "    LEGACY_OUR_SCALE_AT_SNAPSHOT / LEGACY_REFERENCE_SCALE_AT_SNAPSHOT;",
      "  return (value / legacyUnitsPerReference) * OUR_SCALE_AT_SNAPSHOT;",
      "}",
    ].join("\n"),
    "reference-scale controller percent",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "  /**",
      "   * The reference's own `scaleMultiplier` factor, kept alongside the calibrated",
      "   * `transform.scaleMultiplier` percent. Audio-impact automations are calibrated",
      "   * for the shader, but the path renderer must use the raw reference factor.",
      "   */",
      "  referenceScaleMultiplier = 1;",
    ].join("\n"),
    [
      "  /**",
      "   * The reference's own `scaleMultiplier` factor. `transform.scaleMultiplier` is",
      "   * the same value as percent (factor x100) and is shared by the inspector,",
      "   * presets, automations and the path renderer; this mirrors it for the Audio",
      "   * Impact readout and older saves.",
      "   */",
      "  referenceScaleMultiplier = 1;",
      "",
      "  /** Write the percent controller and keep the reference-factor mirror in sync. */",
      "  private setScaleMultiplierPercent(value: number): void {",
      "    const next = Number.isFinite(value) ? value : 100;",
      "    this.objectMapping.set(\"transform.scaleMultiplier\", next);",
      "    this.referenceScaleMultiplier = next / 100;",
      "  }",
      "",
      "  /** Numeric writes (inspector, undo, automations) keep both scale fields in sync. */",
      "  override writeNumber(path: string, value: number): void {",
      "    if (path === \"transform.scaleMultiplier\") {",
      "      this.setScaleMultiplierPercent(value);",
      "      return;",
      "    }",
      "    super.writeNumber(path, value);",
      "  }",
    ].join("\n"),
    "nodes.ts spectrum scale setter",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "      positionX: this.positionX,",
      "      positionY: this.positionY,",
      "      scaleX: this.scaleX,",
      "      scaleY: this.scaleY,",
      "      rotation: this.rotationDegrees(),",
      "      scaleMultiplier: this.referenceScaleMultiplier,",
    ].join("\n"),
    [
      "      // Inspector transform controllers compose on top of the reference item",
      "      // fields so manual edits actually move/resize the path-rendered item.",
      "      // transform.y is positive up (three.js stage convention); the Canvas2D",
      "      // item canvas is positive down.",
      "      positionX: this.positionX + this.readNumber(\"transform.x\"),",
      "      positionY: this.positionY - this.readNumber(\"transform.y\"),",
      "      scaleX:",
      "        this.scaleX *",
      "        (this.readNumber(\"behaviour.scale\") / 100) *",
      "        (this.readNumber(\"transform.width\") / 100),",
      "      scaleY:",
      "        this.scaleY *",
      "        (this.readNumber(\"behaviour.scale\") / 100) *",
      "        (this.readNumber(\"transform.height\") / 100),",
      "      rotation: this.rotationDegrees(),",
      "      scaleMultiplier: this.readNumber(\"transform.scaleMultiplier\") / 100,",
    ].join("\n"),
    "nodes.ts spectrum path transform",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "      scaleMultiplier: this.readNumber(\"transform.scaleMultiplier\"),",
      "      spinSpeed: this.spinSpeed,",
    ].join("\n"),
    [
      "      scaleMultiplier: this.readNumber(\"transform.scaleMultiplier\"),",
      "      scale: this.readNumber(\"behaviour.scale\"),",
      "      spinSpeed: this.spinSpeed,",
    ].join("\n"),
    "nodes.ts spectrum readParams scale",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "    if (params.scaleMultiplier !== undefined) {",
      "      this.objectMapping.set(\"transform.scaleMultiplier\", params.scaleMultiplier);",
      "    }",
    ].join("\n"),
    [
      "    if (params.scaleMultiplier !== undefined) {",
      "      this.setScaleMultiplierPercent(params.scaleMultiplier);",
      "    }",
    ].join("\n"),
    "nodes.ts spectrum applyParams scale",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "          get: () => this.readNumber(\"transform.scaleMultiplier\"),",
      "          set: (v) => this.objectMapping.set(\"transform.scaleMultiplier\", v),",
    ].join("\n"),
    [
      "          get: () => this.readNumber(\"transform.scaleMultiplier\"),",
      "          set: (v) => this.setScaleMultiplierPercent(v),",
    ].join("\n"),
    "nodes.ts spectrum scale slider",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "        this.slider(\"transform.x\", \"X\", {",
      "          parentId: \"transform\",",
      "          min: -100,",
      "          max: 100,",
      "          unit: \"%\",",
      "          get: () => this.readNumber(\"transform.x\"),",
      "          set: (v) => this.objectMapping.set(\"transform.x\", v),",
      "        }),",
      "        this.slider(\"transform.y\", \"Y\", {",
      "          parentId: \"transform\",",
      "          min: -100,",
      "          max: 100,",
      "          unit: \"%\",",
      "          get: () => this.readNumber(\"transform.y\"),",
      "          set: (v) => this.objectMapping.set(\"transform.y\", v),",
      "        }),",
    ].join("\n"),
    [
      "        this.slider(\"transform.x\", \"X\", {",
      "          parentId: \"transform\",",
      "          // 1000-unit reference stage coordinates (AI Studio writes ±500).",
      "          min: -500,",
      "          max: 500,",
      "          step: 1,",
      "          unit: \"\",",
      "          get: () => this.readNumber(\"transform.x\"),",
      "          set: (v) => this.objectMapping.set(\"transform.x\", v),",
      "        }),",
      "        this.slider(\"transform.y\", \"Y\", {",
      "          parentId: \"transform\",",
      "          min: -500,",
      "          max: 500,",
      "          step: 1,",
      "          unit: \"\",",
      "          get: () => this.readNumber(\"transform.y\"),",
      "          set: (v) => this.objectMapping.set(\"transform.y\", v),",
      "        }),",
    ].join("\n"),
    "nodes.ts spectrum position controls",
  );

  replaceOnce(
    path.join(target, "src", "domain", "nodes.ts"),
    [
      "    pass.mesh.visible = true;",
      "    pass.mesh.scale.set(scale * width, scale * height, 1);",
    ].join("\n"),
    [
      "    pass.mesh.visible = true;",
      "    // Shader fallback shares the reference item scale fields with the path renderer.",
      "    pass.mesh.scale.set(scale * width * this.scaleX, scale * height * this.scaleY, 1);",
    ].join("\n"),
    "nodes.ts spectrum shader fallback scale",
  );

  replaceOnce(
    path.join(target, "src", "domain", "import-project.ts"),
    "  if (entry.scaleX !== undefined) setMapping(\"behaviour.scale\", num(entry.scaleX, 1) * 100);",
    [
      "  // Reference scaleX/scaleY remain item-space scales on the node (`node.scaleX`,",
      "  // `node.scaleY` below). `behaviour.scale` is the inspector's uniform Scale",
      "  // multiplier and stays at 100 so the reference values are not applied twice.",
    ].join("\n"),
    "import-project spectrum uniform scale",
  );

  replaceOnce(
    path.join(target, "src", "domain", "presets.ts"),
    [
      "  // Reference factor 2.225 at the 1.026s snapshot (see reference-scale.ts).",
      "  scaleMultiplier: 103,",
      "  scale: 125,",
    ].join("\n"),
    [
      "  // Reference factor 2.225 at the 1.026s snapshot (see reference-scale.ts).",
      "  // Controllers store the factor as percent (2.225x = 222.5%).",
      "  scaleMultiplier: 222.5,",
      "  // The path renderer applies Scale directly; 100 keeps the authored ring size.",
      "  scale: 100,",
    ].join("\n"),
    "presets.ts trap motion scale",
  );

  replaceOnce(
    path.join(target, "src", "domain", "spectrum-reaction.ts"),
    [
      "export function spectrumReactionValue(",
      "  node: { referenceScaleMultiplier: number; readNumber(path: string): number },",
      "  propertyId: SpectrumReactionProperty,",
      "): number {",
      "  return propertyId === \"transform.scaleMultiplier\"",
      "    ? node.referenceScaleMultiplier",
      "    : node.readNumber(propertyId);",
      "}",
    ].join("\n"),
    [
      "export function spectrumReactionValue(",
      "  node: { referenceScaleMultiplier: number; readNumber(path: string): number },",
      "  propertyId: SpectrumReactionProperty,",
      "): number {",
      "  return propertyId === \"transform.scaleMultiplier\"",
      "    ? scaleMultiplierToReference(node.readNumber(propertyId))",
      "    : node.readNumber(propertyId);",
      "}",
    ].join("\n"),
    "spectrum-reaction current value from controller",
  );

  replaceOnce(
    path.join(target, "src", "domain", "project-snapshot.ts"),
    [
      "import {",
      "  createNode,",
      "  type AnyNode,",
      "  type NodeContext,",
      "} from \"./nodes\";",
    ].join("\n"),
    [
      "import {",
      "  createNode,",
      "  SpectrumNode,",
      "  type AnyNode,",
      "  type NodeContext,",
      "} from \"./nodes\";",
      "import { migrateLegacyScaleMultiplier } from \"./reference-scale\";",
    ].join("\n"),
    "project-snapshot imports spectrum migration",
  );

  replaceOnce(
    path.join(target, "src", "domain", "project-snapshot.ts"),
    "export const PROJECT_VERSION = 1;",
    "export const PROJECT_VERSION = 2;",
    "project-snapshot version 2",
  );

  replaceOnce(
    path.join(target, "src", "domain", "project-snapshot.ts"),
    [
      "  const nodes = snapshot.nodes.map((node) => restoreNode(node, ctx));",
      "  Object.assign(project, snapshot.project);",
    ].join("\n"),
    [
      "  const legacyScale = (snapshot.version ?? 1) < 2;",
      "  const nodes = snapshot.nodes.map((node) => restoreNode(node, ctx));",
      "  const savedById = new Map(snapshot.nodes.map((node) => [node.id, node]));",
      "  const spectrumIds = new Set<string>();",
      "  if (legacyScale) {",
      "    for (const node of nodes) {",
      "      if (!(node instanceof SpectrumNode)) continue;",
      "      spectrumIds.add(node.id);",
      "      const props = savedById.get(node.id)?.props ?? {};",
      "      // v1 rendered the raw reference factor; normalise the percent controller",
      "      // to the same visual scale without changing the path renderer's output.",
      "      const referenceFactor = Number(props.referenceScaleMultiplier);",
      "      if (Number.isFinite(referenceFactor)) {",
      "        node.objectMapping.set(\"transform.scaleMultiplier\", referenceFactor * 100);",
      "        node.referenceScaleMultiplier = referenceFactor;",
      "      }",
      "      // The old path renderer ignored behaviour.scale. Preserve the old look",
      "      // where it mirrored the reference scaleX or was Trap Motion's 125% default.",
      "      const scaleX = Number(props.scaleX);",
      "      const scaleY = Number(props.scaleY);",
      "      const behaviourScale = node.readNumber(\"behaviour.scale\");",
      "      if (",
      "        Number.isFinite(scaleX) &&",
      "        scaleX !== 1 &&",
      "        Math.abs(behaviourScale - scaleX * 100) < 0.01",
      "      ) {",
      "        node.objectMapping.set(\"behaviour.scale\", 100);",
      "      } else if (",
      "        (scaleX === 1 || !Number.isFinite(scaleX)) &&",
      "        (scaleY === 1 || !Number.isFinite(scaleY)) &&",
      "        Math.abs(behaviourScale - 125) < 0.01",
      "      ) {",
      "        node.objectMapping.set(\"behaviour.scale\", 100);",
      "      }",
      "    }",
      "  }",
      "  Object.assign(project, snapshot.project);",
    ].join("\n"),
    "project-snapshot restore spectrum scale migration",
  );

  replaceOnce(
    path.join(target, "src", "domain", "project-snapshot.ts"),
    "  project.automations = cloneJson(snapshot.automations ?? []);",
    [
      "  project.automations = cloneJson(snapshot.automations ?? []);",
      "  if (legacyScale) {",
      "    for (const automation of project.automations) {",
      "      if (automation.type !== \"audioImpact\" || !automation.impact) continue;",
      "      const direct =",
      "        Boolean(automation.nodeId) &&",
      "        spectrumIds.has(automation.nodeId ?? \"\") &&",
      "        automation.propertyId === \"transform.scaleMultiplier\";",
      "      const connected = Object.entries(automation.connections ?? {}).some(",
      "        ([objectId, properties]) =>",
      "          spectrumIds.has(objectId) &&",
      "          properties.includes(\"transform.scaleMultiplier\"),",
      "      );",
      "      if (!direct && !connected) continue;",
      "      const impact = automation.impact;",
      "      impact.min = migrateLegacyScaleMultiplier(impact.min);",
      "      impact.max = migrateLegacyScaleMultiplier(impact.max);",
      "      if (typeof impact.deltaDecay === \"number\") {",
      "        impact.deltaDecay = migrateLegacyScaleMultiplier(impact.deltaDecay);",
      "      }",
      "      if (typeof impact.deltaThreshold === \"number\") {",
      "        impact.deltaThreshold = migrateLegacyScaleMultiplier(impact.deltaThreshold);",
      "      }",
      "    }",
      "  }",
    ].join("\n"),
    "project-snapshot restore legacy scale impacts",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "    const previous = Number(previousValue ?? node.objectMapping.get(propertyId) ?? 0);",
      "    if (!coalescer.shouldCoalesce(`${project.id}:${node.id}:${propertyId}`)) {",
      "      history.push({",
      "        label: `change ${label}`,",
      "        undo: () => {",
      "          node.writeNumber(propertyId, previous);",
      "          refreshInspector();",
      "        },",
      "        redo: () => {",
      "          node.writeNumber(propertyId, Number(value));",
      "          refreshInspector();",
      "        },",
      "      });",
      "    } else {",
      "      node.writeNumber(propertyId, Number(value));",
      "    }",
    ].join("\n"),
    [
      "    const previous = Number(previousValue ?? node.objectMapping.get(propertyId) ?? 0);",
      "    const next = Number(value);",
      "    // A manual Scale multiplier edit would be overwritten on the next playing",
      "    // frame when an Audio Impact row pumps the same controller. Rebase that",
      "    // automation's range by the same ratio so the new size sticks.",
      "    const scaleAutomations =",
      "      propertyId === \"transform.scaleMultiplier\" && node instanceof SpectrumNode",
      "        ? spectrumScaleAudioImpactAutomations(node.id)",
      "        : [];",
      "    const beforeScale = scaleAutomations.map((automation) => ({",
      "      automation,",
      "      impact: automation.impact ? { ...automation.impact } : null,",
      "    }));",
      "    const ratio = previous > 0 && Number.isFinite(previous) ? next / previous : 1;",
      "    if (Number.isFinite(ratio) && ratio > 0 && ratio !== 1) {",
      "      for (const automation of scaleAutomations) {",
      "        if (!automation.impact) continue;",
      "        automation.impact.min *= ratio;",
      "        automation.impact.max *= ratio;",
      "        if (typeof automation.impact.deltaDecay === \"number\") {",
      "          automation.impact.deltaDecay *= ratio;",
      "        }",
      "        if (typeof automation.impact.deltaThreshold === \"number\") {",
      "          automation.impact.deltaThreshold *= ratio;",
      "        }",
      "      }",
      "    }",
      "    const afterScale = scaleAutomations.map((automation) => ({",
      "      automation,",
      "      impact: automation.impact ? { ...automation.impact } : null,",
      "    }));",
      "    const restoreScale = (",
      "      snapshots: Array<{",
      "        automation: (typeof scaleAutomations)[number];",
      "        impact: NonNullable<(typeof scaleAutomations)[number][\"impact\"]> | null;",
      "      }>,",
      "    ): void => {",
      "      for (const entry of snapshots) {",
      "        if (entry.impact) entry.automation.impact = { ...entry.impact };",
      "      }",
      "    };",
      "    if (!coalescer.shouldCoalesce(`${project.id}:${node.id}:${propertyId}`)) {",
      "      history.push({",
      "        label: `change ${label}`,",
      "        undo: () => {",
      "          node.writeNumber(propertyId, previous);",
      "          restoreScale(beforeScale);",
      "          refreshInspector();",
      "        },",
      "        redo: () => {",
      "          node.writeNumber(propertyId, next);",
      "          restoreScale(afterScale);",
      "          refreshInspector();",
      "        },",
      "      });",
      "    } else {",
      "      node.writeNumber(propertyId, next);",
      "    }",
    ].join("\n"),
    "main.ts spectrum scale automation rebase",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      '    if (target && ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName)) return;',
      "    const key = event.key.toLowerCase();",
    ].join("\n"),
    [
      '    if (target && ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName)) return;',
      "    // The AI chat is readable content, not a canvas selection. Let Ctrl+C copy",
      "    // the selected message text instead of the composition selection.",
      "    const selection = window.getSelection();",
      "    const anchor = selection?.anchorNode;",
      "    const anchorElement =",
      "      anchor instanceof Element ? anchor : anchor?.parentElement ?? null;",
      '    if (target?.closest("#ai-panel") || anchorElement?.closest("#ai-panel")) {',
      "      return;",
      "    }",
      "    const key = event.key.toLowerCase();",
    ].join("\n"),
    "main.ts AI transcript copy shortcut",
  );

  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "function spectrumReactionAutomation(nodeId: string): Automation | null {",
    ].join("\n"),
    [
      "/** Enabled Audio Impact rows currently pumping a Spectrum's scale controller. */",
      "function spectrumScaleAudioImpactAutomations(nodeId: string): Automation[] {",
      "  return project.automations.filter((automation) => {",
      "    if (automation.type !== \"audioImpact\" || !automation.impact) return false;",
      "    if (automation.nodeId === nodeId && automation.propertyId === \"transform.scaleMultiplier\") {",
      "      return true;",
      "    }",
      "    return Object.entries(automation.connections ?? {}).some(",
      "      ([objectId, properties]) =>",
      "        objectId === nodeId && properties.includes(\"transform.scaleMultiplier\"),",
      "    );",
      "  });",
      "}",
      "",
      "function spectrumReactionAutomation(nodeId: string): Automation | null {",
    ].join("\n"),
    "main.ts spectrum scale automation lookup",
  );

  // The header had no click handler, so the group could not be closed.
  replaceOnce(
    path.join(target, "src", "ui", "inspector.ts"),
    [
      "    if (!this.open.has(\"layers\")) this.open.add(\"layers\");",
      "",
      "    const headRow = document.createElement(\"div\");",
      "    headRow.className = \"group-head-row\";",
      "",
      "    const head = document.createElement(\"button\");",
      "    head.className = \"group-head\";",
      "    const twist = document.createElement(\"span\");",
      "    twist.className = \"twist\";",
      "    twist.append(icon(\"expand_more\", 14));",
      "    head.append(twist, document.createTextNode(GROUP_LABELS.layers));",
      "",
    ].join("\n"),
    [
      "    // Open by default, so the set remembers a closed group instead.",
      "    const closedKey = \"layers:closed\";",
      "    const isClosed = () => this.open.has(closedKey);",
      "    section.classList.toggle(\"collapsed\", isClosed());",
      "",
      "    const headRow = document.createElement(\"div\");",
      "    headRow.className = \"group-head-row\";",
      "",
      "    const head = document.createElement(\"button\");",
      "    head.className = \"group-head\";",
      "    const twist = document.createElement(\"span\");",
      "    twist.className = \"twist\";",
      "    twist.append(icon(isClosed() ? \"chevron_right\" : \"expand_more\", 14));",
      "    head.append(twist, document.createTextNode(GROUP_LABELS.layers));",
      "    head.addEventListener(\"click\", () => {",
      "      if (isClosed()) this.open.delete(closedKey);",
      "      else this.open.add(closedKey);",
      "      section.classList.toggle(\"collapsed\", isClosed());",
      "      twist.replaceChildren(icon(isClosed() ? \"chevron_right\" : \"expand_more\", 14));",
      "    });",
      "",
    ].join("\n"),
    "inspector spectrum layers collapse",
  );

  // The captured reference projects are not shipped, so nothing may offer them.
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "  const creations = document.createElement(\"button\");",
      "  creations.type = \"button\";",
      "  creations.className = \"analyzer-user\";",
      "  creations.textContent = \"Creations (decompiled)\";",
      "  creations.title = \"Load a captured reference project\";",
      "  creations.addEventListener(\"click\", () => void openCreationsBrowser());",
      "  root.append(creations);",
      "",
      "  const templates = document.createElement(\"button\");",
      "  templates.type = \"button\";",
      "  templates.className = \"analyzer-user\";",
      "  templates.textContent = \"Templates\";",
      "  templates.addEventListener(\"click\", () => setLeftPanel(\"templates\"));",
      "  root.append(templates);",
      "",
      "",
    ].join("\n"),
    "",
    "main.ts projects panel reference project buttons",
  );
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "  { label: \"Templates\", action: () => setLeftPanel(\"templates\") },",
      "",
    ].join("\n"),
    "",
    "main.ts command palette templates entry",
  );

  // 75 Mbps at 4K made hour-long mixes of 40 GB and more.
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "/** Reference defaults: bitrate tracks the chosen resolution. */",
      "function defaultExportBitrate(height: number): number {",
      "  if (height <= 360) return 5;",
      "  if (height <= 480) return 5;",
      "  if (height <= 720) return 15;",
      "  if (height <= 1080) return 25;",
      "  if (height <= 1440) return 50;",
      "  if (height <= 2160) return 75;",
      "  return 16;",
      "}",
    ].join("\n"),
    [
      "/** Default bitrate by the short side; mirrors electron/shared/export-bitrate.ts. */",
      "function defaultExportBitrate(width: number, height: number): number {",
      "  const side = Math.min(width, height);",
      "  if (side <= 480) return 5;",
      "  if (side <= 720) return 8;",
      "  if (side <= 1080) return 12;",
      "  if (side <= 1440) return 20;",
      "  if (side <= 2160) return 40;",
      "  return 80;",
      "}",
    ].join("\n"),
    "main.ts default export bitrate",
  );
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "bitrate: defaultExportBitrate(720),",
    ].join("\n"),
    [
      "bitrate: defaultExportBitrate(1280, 720),",
    ].join("\n"),
    "main.ts default export settings bitrate",
  );
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "defaults.bitrate = defaultExportBitrate(project.height);",
    ].join("\n"),
    [
      "defaults.bitrate = defaultExportBitrate(project.width, project.height);",
    ].join("\n"),
    "main.ts export dialog project bitrate",
  );
  replaceOnce(
    path.join(target, "src", "main.ts"),
    [
      "    const height = Number(resolution.value.split(\"x\")[1]) || 720;",
      "    bitrate.value = String(defaultExportBitrate(height));",
    ].join("\n"),
    [
      "    const [width, height] = resolution.value.split(\"x\").map(Number);",
      "    bitrate.value = String(defaultExportBitrate(width || 1280, height || 720));",
    ].join("\n"),
    "main.ts export dialog resolution bitrate",
  );

  const themePatch = path.join(target, "patches", "theme.css");
  if (fs.existsSync(themePatch)) {
    fs.appendFileSync(
      path.join(target, "src", "styles.css"),
      "\n" + readText(themePatch).replace(/\r\n/g, "\n"),
    );
  }

  // The AI stylesheet is Camxora-owned. Keep it out of src/styles.css so AI
  // style edits never change the upstream tree hash.
  replaceOnce(
    path.join(target, "index.html"),
    '<link rel="stylesheet" href="/src/styles.css" />',
    [
      '<link rel="stylesheet" href="/src/styles.css" />',
      `    <link rel="stylesheet" href="${AI_STYLE_LINK}" />`,
    ].join("\n"),
    "index.html AI styles",
  );

  // Layout 1 owns the full-height left column. The wrapper keeps rail,
  // composition and AI chat in one flex column; other presets use
  // `display: contents` and keep their original grid placement.
  replaceOnce(
    path.join(target, "index.html"),
    '      <nav id="rail">',
    ['      <div id="left-column">', '      <nav id="rail">'].join("\n"),
    "index.html AI left column",
  );
  replaceOnce(
    path.join(target, "index.html"),
    '      <div id="split-left" class="splitter" title="Resize composition panel"></div>',
    [
      '      <aside id="ai-panel" aria-label="AI Studio">',
      '        <div class="panel-head">',
      '          <span class="panel-title">AI Studio</span>',
      "        </div>",
      '        <div class="ai-panel-body">',
      '          <p class="ai-panel-hint">',
      "            Describe the visualizer you want. The AI builds it in the preview while you watch.",
      "          </p>",
      "        </div>",
      "      </aside>",
      "",
      '      <div id="ai-split" class="splitter" title="Resize AI Studio"></div>',
      "      </div>",
      "",
      '      <div id="split-left" class="splitter" title="Resize composition panel"></div>',
    ].join("\n"),
    "index.html AI panel",
  );

  writeGeneratedPackageJson(path.join(target, "package.json"), path.join(target, "package.json"));
  fs.writeFileSync(path.join(target, "vite.config.ts"), VITE_CONFIG);

  const hash = hashTree(target);
  const files = walk(target).filter(
    (relative) =>
      relative !== "UPSTREAM.md" && !relative.split(path.sep).join("/").startsWith("node_modules/"),
  );

  const upstream = [
    "# Vendored Rea/Vizzy editor",
    "",
    "> Generated by `scripts/sync-vizzy.mjs`. Do not edit `src/`, `public/`, `index.html`,",
    "> `package.json`, `package-lock.json`, `tsconfig.json` or `vite.config.ts` by hand:",
    "> the next sync overwrites them. Host changes belong in `patches/`.",
    "> **Exception:** `src/ai/**` is Camxora-owned and preserved across syncs.",
    "",
    "| Field | Value |",
    "|---|---|",
    `| Source | \`${sourceRoot.replaceAll("\\", "/")}\` |`,
    `| Synced at | ${new Date().toISOString()} |`,
    `| Files in tree | ${files.length} |`,
    `| Public dirs | ${PUBLIC_DIRS.map((entry) => `\`${entry}/\``).join(", ")} (no \`creations/\`) |`,
    `| Camxora-owned | \`src/ai/**\` (preserved), \`patches/**\` |`,
    "",
    `Vendored tree sha256: \`${hash}\``,
    "",
    "The hash excludes `src/ai/**`, `patches/ai.css` and `UPSTREAM.md`; it verifies",
    "the upstream tree plus the base patches, so editing AI code does not break `--check`.",
    "",
    "## Patch set",
    "",
    "Applied by the sync script, with anchors that fail loudly when Rea moves:",
    "",
    "| Patch | Where | What |",
    "|---|---|---|",
    "| Boot entry | `index.html` | `/src/main.ts` → `/src/host/boot.ts` (editor first, adapter second) |",
    "| AI panel boot | `src/host/boot.ts` | imports the AI bridge, panel shell and host-client wiring |",
    "| Host adapter | `src/host/host-adapter.ts` | `window.__vizzyTest`, dirty tracking, native open/save state |",
    "| Bridge contract | `src/host/bridge.ts` | `window.camxoraVizzy` types injected by `electron/vizzy-preload.ts` |",
    "| Native save | `src/main.ts` | `saveProjectLocally()` routes to the host when the bridge exists |",
    "| Native export hooks | `src/main.ts` | `runExport()` reports progress and honours the host's cancel flag |",
    "| Native export runner | `src/main.ts` | host `export-run` drives `runExport()` with a chunk-streaming save handle |",
    "| AI Studio source | `src/ai/**` | Camxora-owned registry, commands and AI panel; **preserved**, never overwritten |",
    "| AI Studio styles | `index.html` | links `/src/ai/ai.css` after the base stylesheet |",
    "| AI Studio layout | `index.html` + `src/ai/ai.css` | full-height left column and timeline spanning preview + inspector |",
    "| AI command host | `src/main.ts` | inserts `patches/main-ai-host.ts` and the `installCommandHost` import |",
    "",
    "## Rebuild",
    "",
    "```powershell",
    "node scripts/sync-vizzy.mjs --check    # verify the vendored hash",
    "npm --prefix vizzy ci",
    "npm --prefix vizzy run build           # → desktop-electron/vizzy-dist",
    "```",
    "",
    "## Not vendored",
    "",
    "`public/creations/` (265 MB reference captures), `.shots/`, `node_modules/`,",
    "`test-*.mjs`, `verify-*.mjs`, `audit-presets.mjs`, Rea docs and the coi service",
    "worker (`coi-sw.js`): the Electron host delivers COOP/COEP itself.",
    "",
  ].join("\n");
  fs.writeFileSync(path.join(target, "UPSTREAM.md"), upstream);

  return { target, hash, files: files.length };
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    usage();
    return;
  }

  const target = path.join(appRoot, "vizzy");
  assertTarget(target);

  if (args.check) {
    const recorded = readRecordedHash(path.join(target, "UPSTREAM.md"));
    const actual = hashTree(target);
    if (!recorded) throw new Error("UPSTREAM.md is missing a recorded hash; run the sync first.");
    if (recorded !== actual) {
      throw new Error(
        `Vendored tree does not match UPSTREAM.md (recorded ${recorded}, actual ${actual}).`,
      );
    }
    process.stdout.write(`vizzy tree ok (${recorded.slice(0, 12)})\n`);
    return;
  }

  const source = path.resolve(args.source);
  const result = sync(source);
  process.stdout.write(
    `synced ${result.files} files from ${source} → ${path.relative(repoRoot, result.target)}\n` +
      `vendored sha256 ${result.hash}\n`,
  );
}

try {
  main();
} catch (error) {
  process.stderr.write(`sync-vizzy failed: ${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
}

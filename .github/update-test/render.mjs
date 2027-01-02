import fs from "node:fs"; import path from "node:path"; import { exe, open, readLog, sleep } from "./lib.mjs";
const data = path.join(process.env.APPDATA, "Camxora Desktop"); const run = "D:\\Test Folder\\Music\\channel-one\\run-one"; fs.mkdirSync(run, { recursive: true });
const tpl = path.join(data, "templates", "t1"); fs.mkdirSync(tpl, { recursive: true });
fs.copyFileSync(path.join(process.env.ROOT, "desktop-electron/tests/fixtures/vizzy/trap-motion.camxora-vizzy.json"), path.join(tpl, "template.json"));
fs.writeFileSync(path.join(tpl, "pipeline.json"), JSON.stringify({ schemaVersion: 1, name: "T", kind: "long", project: "template.json", output: { width: 640, height: 360, fps: 30 }, duration: { mode: "audio" }, bindings: { audio: { mode: "replace" } }, requirements: { renderer: "vizzy", minVersion: "2.0.0", features: [] }, createdAt: new Date().toISOString() }));
function wav(file, hz) { const n = 44100 * 3, d = Buffer.alloc(n * 2); for (let i = 0; i < n; i++) d.writeInt16LE(Math.round(Math.sin((2 * Math.PI * hz * i) / 44100) * 8000), i * 2); const h = Buffer.alloc(44); h.write("RIFF", 0); h.writeUInt32LE(36 + d.length, 4); h.write("WAVEfmt ", 8); h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20); h.writeUInt16LE(1, 22); h.writeUInt32LE(44100, 24); h.writeUInt32LE(88200, 28); h.writeUInt16LE(2, 32); h.writeUInt16LE(16, 34); h.write("data", 36); h.writeUInt32LE(d.length, 40); fs.writeFileSync(file, Buffer.concat([h, d])); }
wav(path.join(run, "1. One_OK.wav"), 220); wav(path.join(run, "2. Two_OK.wav"), 330);
const res = path.join(path.dirname(exe()), "resources", "ffmpeg"); console.log("bundled", fs.readdirSync(res).join("|"));
const { app, page, info } = await open(); console.log("app", info.version, "ffmpeg", JSON.stringify(await page.evaluate(() => window.camxora.ffmpeg.available())));
const list = () => page.evaluate(() => window.camxora.pipeline.list());
const wait = async (label) => { const t = Date.now(); for (;;) { const s = await list(); const j = s.data.jobs; if (j.length && !s.data.running && j.every((x) => ["done", "failed", "cancelled"].includes(x.status))) { console.log(label, Date.now() - t, "ms", JSON.stringify(j.map((x) => [x.title, x.status, x.error])), "batch", JSON.stringify(s.data.batches.map((b) => [b.status, b.error, b.mergedOutput])), "files", fs.readdirSync(run).join("|")); return; } if (Date.now() - t > 240000) { console.log(label, "TIMEOUT", JSON.stringify(s.data).slice(0, 900)); return; } await sleep(700); } };
console.log("enqueue", JSON.stringify(await page.evaluate((dir) => window.camxora.pipeline.enqueue({ batchId: "b1:long:p1:OK", outputDir: dir, merge: true, mergeName: "album", autostart: true, jobs: [1, 2].map((n) => ({ branch: "long", templateId: "t1", audioDir: dir, audioBranch: "ok", title: n === 1 ? "One" : "Two", album: "Album" })) }), run)));
await wait("first render");
const ids = (await list()).data.jobs.map((j) => j.id); console.log("force", JSON.stringify(await page.evaluate((q) => window.camxora.pipeline.force(q), { mode: "force", jobIds: ids }))); await sleep(1500); await wait("force");

const force = () => page.evaluate((q) => window.camxora.pipeline.force(q), { mode: "force", jobIds: ids });
const avail = async () => JSON.stringify(await page.evaluate(() => window.camxora.ffmpeg.available()));
// A wrong path in Settings falls back to the built-in copy.
const other = path.join(process.env.RUNNER_TEMP, "player.exe"); fs.writeFileSync(other, "x");
await page.evaluate((p) => window.camxora.preferences.setDevice({ ffmpegPath: p }), other); console.log("wrong path: available", await avail());
await force(); await sleep(1500); await wait("force with wrong path");
// Built-in ffprobe gone: refuse and keep every video.
const probeExe = path.join(res, "ffprobe.exe"); fs.renameSync(probeExe, probeExe + ".bak"); const before = fs.readdirSync(run).join("|");
console.log("no ffprobe: available", await avail(), "force", JSON.stringify(await force())); await sleep(1500);
console.log("files kept", before === fs.readdirSync(run).join("|")); fs.renameSync(probeExe + ".bak", probeExe);
console.log("LOG", readLog().split("\n").filter((l) => /error|warn|refused|regenerate/.test(l)).slice(-12).join("\n").slice(0, 3500)); await app.close();

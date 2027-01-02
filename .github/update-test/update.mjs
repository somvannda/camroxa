import fs from "node:fs"; import path from "node:path"; import { open, readLog, sleep } from "./lib.mjs";
fs.mkdirSync("C:\\MySuno", { recursive: true });
const one = await open(); console.log("installed", one.info.version); if (one.info.version !== process.env.FROM) throw new Error("wrong start");
await one.page.evaluate(() => window.camxora.preferences.setDevice({ sunoOutputDir: "C:\\MySuno" }));
const { DatabaseSync } = await import("node:sqlite"); const db = new DatabaseSync(path.join(process.env.APPDATA, "Camxora Desktop", "camxora.db"));
db.exec("INSERT INTO pipeline_batches (batch_id, output_dir, merge, merged_output, status, error, created_at, updated_at) VALUES ('stuck-run', 'C:\\MySuno', 1, NULL, 'merging', NULL, 1, 1)"); db.close();
const before = await one.page.evaluate(() => window.camxora.pipeline.list()); console.log("before update:", before.data.batches.map((b) => b.batchId + "=" + b.status).join());
for (let i = 0; !/New version 2\.8\.2 has been downloaded/.test(readLog()); i++) { if (i > 180) throw new Error("no download\n" + readLog().slice(-3000)); await sleep(1000); }
await sleep(3000); console.log("downloaded; clicking Restart & install");
one.page.evaluate(() => window.camxora.updates.install()).catch(() => {});
for (let i = 0; !/"app ready","detail":\{"version":"2\.8\.2"/.test(readLog()); i++) { if (i > 180) throw new Error("did not restart\n" + readLog().slice(-3000)); await sleep(1000); }
console.log("2.8.2 restarted by itself"); await sleep(8000);
const { execSync } = await import("node:child_process"); try { execSync("taskkill /F /IM Camxora.exe"); } catch {} await sleep(3000);
const two = await open(); const kept = await two.page.evaluate(() => window.camxora.preferences.getDevice?.());
const list = await two.page.evaluate(() => window.camxora.pipeline.list()); const PIPE = list.data.batches.map((b) => b.batchId + "=" + b.status).join(); console.log("now", two.info.version, JSON.stringify(kept)); if (two.info.version !== "2.8.2") throw new Error("not updated");
if (kept && !JSON.stringify(kept).includes("MySuno")) throw new Error("settings lost"); await two.app.close();
const after = PIPE; console.log("after update:", after); if (after !== "stuck-run=failed" && after !== "stuck-run=idle") throw new Error("still stuck");
if (/"level":"error"/.test(readLog())) console.log("errors:", readLog().split("\n").filter((l) => l.includes('"level":"error"')).slice(0, 5)); console.log("UPDATE TEST PASSED");

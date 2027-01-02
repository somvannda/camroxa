import fs from "node:fs"; import { open, readLog, sleep } from "./lib.mjs";
fs.mkdirSync("C:\\MySuno", { recursive: true });
const one = await open(); console.log("installed", one.info.version); if (one.info.version !== "2.8.0") throw new Error("not 2.8.0");
await one.page.evaluate(() => window.camxora.preferences.setDevice({ sunoOutputDir: "C:\\MySuno" }));
for (let i = 0; !/New version 2\.8\.1 has been downloaded/.test(readLog()); i++) { if (i > 180) throw new Error("no download\n" + readLog().slice(-3000)); await sleep(1000); }
await sleep(3000); console.log("downloaded; clicking Restart & install");
one.page.evaluate(() => window.camxora.updates.install()).catch(() => {});
for (let i = 0; !/"app ready","detail":\{"version":"2\.8\.1"/.test(readLog()); i++) { if (i > 180) throw new Error("did not restart\n" + readLog().slice(-3000)); await sleep(1000); }
console.log("2.8.1 restarted by itself"); await sleep(8000);
const { execSync } = await import("node:child_process"); try { execSync("taskkill /F /IM Camxora.exe"); } catch {} await sleep(3000);
const two = await open(); const kept = await two.page.evaluate(() => window.camxora.preferences.getDevice?.());
console.log("now", two.info.version, JSON.stringify(kept)); if (two.info.version !== "2.8.1") throw new Error("not updated");
if (kept && !JSON.stringify(kept).includes("MySuno")) throw new Error("settings lost"); await two.app.close();
if (/"level":"error"/.test(readLog())) console.log("errors:", readLog().split("\n").filter((l) => l.includes('"level":"error"')).slice(0, 5)); console.log("UPDATE TEST PASSED");

import fs from "node:fs"; import path from "node:path"; import { _electron } from "playwright";
export const logs = path.join(process.env.APPDATA, "Camxora Desktop", "logs");
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export function readLog() { try { return fs.readdirSync(logs).filter((n) => n.endsWith(".log")).map((n) => fs.readFileSync(path.join(logs, n), "utf8")).join("\n"); } catch { return ""; } }
export function exe() {
  for (const base of [path.join(process.env.LOCALAPPDATA, "Programs"), process.env.ProgramFiles, process.env["ProgramFiles(x86)"]]) {
    for (const dir of fs.existsSync(base) ? fs.readdirSync(base) : []) { const f = path.join(base, dir, "Camxora.exe"); if (fs.existsSync(f)) return f; }
  }
  throw new Error("Camxora.exe not found");
}
export async function open() {
  const app = await _electron.launch({ executablePath: exe(), args: [] }); const page = await app.firstWindow();
  await page.waitForLoadState("domcontentloaded"); const info = await page.evaluate(() => window.camxora.app.info());
  await page.getByText("Welcome back.", { exact: true }).waitFor({ timeout: 60000 }); return { app, page, info };
}

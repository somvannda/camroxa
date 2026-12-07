import { app, ipcMain, type BrowserWindow } from "electron";
import { z } from "zod";
import { checkForUpdate, openUpdateDownload } from "../services/updates";
import type { UpdateManager } from "../services/update-manager";
import { fail, ok } from "../shared/types";
import { toError } from "./errors";

const openUpdateSchema = z.object({
  version: z.string().min(1),
  url: z.string().url().optional(),
  mandatory: z.boolean().optional(),
  notes: z.string().optional(),
});

export interface UpdatesIpcOptions {
  getWindow: () => BrowserWindow | null;
  /** Absent when the updater is not available (dev checkout, bad feed). */
  manager: UpdateManager | null;
}

export function registerUpdatesIpc(options: UpdatesIpcOptions): void {
  const { getWindow, manager } = options;

  manager?.onChange((state) => {
    const window = getWindow();
    if (!window || window.webContents.isDestroyed()) return;
    window.webContents.send("updates:changed", state);
  });

  ipcMain.handle("updates:check", async () => {
    try {
      return ok(await checkForUpdate(app.getVersion()));
    } catch (error) {
      return toError(error);
    }
  });

  ipcMain.handle("updates:state", () => ok(manager?.state() ?? null));

  ipcMain.handle("updates:install", () => {
    if (!manager?.install()) {
      return fail("UPDATE_NOT_READY", "No downloaded update is waiting to install.");
    }
    return ok(true);
  });

  ipcMain.handle("updates:retry", () => ok(Boolean(manager?.check())));

  ipcMain.handle("updates:open", async (_event, payload: unknown) => {
    try {
      const input = openUpdateSchema.parse(payload);
      const opened = await openUpdateDownload({
        version: input.version,
        url: input.url,
        mandatory: input.mandatory ?? false,
        notes: input.notes,
      });
      return opened
        ? ok(true)
        : fail("UPDATE_URL_MISSING", "This update has no download link yet.");
    } catch (error) {
      return toError(error);
    }
  });
}

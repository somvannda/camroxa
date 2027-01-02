import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { resolveRunPath, runKeyOf, withMovedRun } from "../../electron/shared/run-folders";
import { createDatabase } from "../../electron/services/database";
import { enqueuePipelineJobs, listQueue, updateQueueJob } from "../../electron/services/pipeline-queue";
import {
  chooseRunFolder,
  moveRunVideos,
  prepareRunFolder,
  retargetRunJobs,
} from "../../electron/services/run-folder-change";

let base = "";
const dir = (...parts: string[]): string => {
  const target = path.join(base, ...parts);
  fs.mkdirSync(target, { recursive: true });
  return target;
};

beforeEach(() => {
  base = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-run-"));
});
afterEach(() => {
  fs.rmSync(base, { recursive: true, force: true });
});

describe("moved run folders", () => {
  const key = "bass-drive\\010227_Album";

  it("resolves a key under the Suno folder until the run is moved", () => {
    const root = path.join(base, "Suno");
    expect(resolveRunPath(key, root, {})).toBe(path.resolve(root, key));
  });

  it("finds the run, its files and its old absolute path in the new folder", () => {
    const root = path.join(base, "Suno");
    const currentDir = path.join(root, "bass-drive", "010227_Album");
    const newDir = path.join(base, "Other", "deep", "My Run");
    const folders = withMovedRun({}, { root, currentDir, currentKey: key, newDir });
    for (const value of [key, "Bass-Drive/010227_album", runKeyOf(newDir), currentDir]) {
      expect(resolveRunPath(value, root, folders)).toBe(newDir);
    }
    expect(resolveRunPath(`${key}\\1. Song_OK.mp3`, root, folders)).toBe(
      path.join(newDir, "1. Song_OK.mp3"),
    );
    expect(resolveRunPath("bass-drive\\010327_Next", root, folders)).toBe(
      path.resolve(root, "bass-drive\\010327_Next"),
    );
  });

  it("follows a second move and forgets a run that came home", () => {
    const root = path.join(base, "Suno");
    const home = path.join(root, "ch", "run");
    const first = path.join(base, "a", "one");
    const second = path.join(base, "b", "two");
    let folders = withMovedRun({}, { root, currentDir: home, newDir: first });
    folders = withMovedRun(folders, { root, currentDir: first, newDir: second });
    expect(resolveRunPath("ch\\run", root, folders)).toBe(second);
    expect(resolveRunPath("a\\one", root, folders)).toBe(second);
    folders = withMovedRun(folders, { root, currentDir: second, newDir: home });
    expect(folders["ch\\run"]).toBeUndefined();
    expect(resolveRunPath("b\\two", root, folders)).toBe(home);
  });
});

describe("chooseRunFolder", () => {
  it("never lets a run take over a shared folder", () => {
    const root = dir("Suno");
    const currentDir = dir("Suno", "ch", "run");
    const busy = dir("x", "Videos");
    fs.writeFileSync(path.join(busy, "holiday.mp4"), "x");
    const empty = dir("x", "Empty");
    const pick = (picked: string) => chooseRunFolder({ picked, currentDir, root });
    expect(pick(busy)).toBe(path.join(busy, "run"));
    expect(pick(empty)).toBe(empty);
    expect(pick(root)).toBe(path.join(root, "ch", "run"));
  });
});

describe("changing the folder", () => {
  it("copies local songs, downloads only the missing one and moves the queue", async () => {
    const store = createDatabase(":memory:");
    const currentDir = dir("Suno", "ch", "run");
    const newDir = dir("New", "run");
    const write = (name: string) => fs.writeFileSync(path.join(currentDir, name), name);
    ["1. A_OK.mp3", "background-16x9.png", "1. A.mp4", "album.mp4"].forEach(write);

    const fetched: string[] = [];
    const prepared = await prepareRunFolder({
      currentDir,
      newDir,
      items: [
        { task_id: "t1", download_url: "https://x/1", target_path: "ch\\run\\1. A_OK.mp3" },
        { task_id: "t2", download_url: "https://x/2", target_path: "ch\\run\\2. B_OK.mp3" },
        {
          task_id: "t3",
          download_url: "https://x/gone",
          target_path: "ch\\run\\3. C_OK.mp3",
        },
      ],
      download: async (url, target) => {
        fetched.push(url);
        if (url.endsWith("gone")) throw new Error("HTTP 404");
        fs.writeFileSync(target, "song");
      },
    });
    expect(fetched).toEqual(["https://x/2", "https://x/gone"]);
    expect(prepared).toMatchObject({
      copied: 1,
      downloaded: 1,
      skipped: 1,
      failed: 1,
      reason: "HTTP 404",
      readyTaskIds: ["t1", "t2"],
    });

    const job = (batchId: string, title: string, outputDir: string) => ({
      batchId,
      branch: "long" as const,
      templateId: "tpl",
      audioPath: path.join(outputDir, `${title}_OK.mp3`),
      backgroundPath: path.join(outputDir, "background-16x9.png"),
      outputDir,
      title,
    });
    const otherDir = dir("Suno", "ch2", "run");
    const [mine] = enqueuePipelineJobs(store, [
      job("ext:long:p:OK", "1. A", currentDir),
      job("ext:long:q:ALT", "1. A", otherDir),
    ]);
    updateQueueJob(store, mine.id, {
      status: "done",
      output: path.join(currentDir, "1. A.mp4"),
    });
    store.upsertBatch({
      batchId: "ext:long:p:OK",
      outputDir: currentDir,
      merge: true,
      mergeName: "album",
      mergedOutput: path.join(currentDir, "album.mp4"),
      status: "done",
      error: null,
      createdAt: 1,
      updatedAt: 1,
    });

    const moved = await moveRunVideos(currentDir, newDir);
    expect(moved.size).toBe(2);
    const changed = retargetRunJobs(store, { externalBatchId: "ext", currentDir, newDir, moved });
    expect(changed).toEqual([mine.id]);
    const row = listQueue(store).find((item) => item.id === mine.id);
    expect(row).toMatchObject({
      status: "done",
      outputDir: newDir,
      audioPath: path.join(newDir, "1. A_OK.mp3"),
      backgroundPath: path.join(newDir, "background-16x9.png"),
      output: path.join(newDir, "1. A.mp4"),
    });
    expect(store.getBatch("ext:long:p:OK")).toMatchObject({
      outputDir: newDir,
      mergedOutput: path.join(newDir, "album.mp4"),
    });
    expect(listQueue(store).find((item) => item.id !== mine.id)?.outputDir).toBe(otherDir);
    store.close();
  });
});

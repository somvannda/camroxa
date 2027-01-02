import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { migrateTemplateExportBitrates } from "../../electron/services/video-templates";

const roots: string[] = [];

function tempRoot(): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-bitrate-"));
  roots.push(root);
  return root;
}

function writePipeline(root: string, id: string, pipeline: unknown): void {
  const dir = path.join(root, id);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, "pipeline.json"), JSON.stringify(pipeline, null, 2), "utf8");
}

type Pipeline = { export?: { bitrate?: number } };
function readPipeline(root: string, id: string): Pipeline {
  return JSON.parse(fs.readFileSync(path.join(root, id, "pipeline.json"), "utf8")) as Pipeline;
}

afterEach(() => {
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});

describe("template export bitrate migration", () => {
  it("caps the old 25 Mbps 1080p default", () => {
    const root = tempRoot();
    writePipeline(root, "old", {
      output: { width: 1920, height: 1080, fps: 30 },
      export: { width: 1920, height: 1080, fps: 30, format: "mp4", bitrate: 25 },
    });
    expect(migrateTemplateExportBitrates(root)).toBe(1);
    expect(readPipeline(root, "old").export?.bitrate).toBe(12);
  });

  it("lowers the old 75 Mbps default for 4K videos and reels", () => {
    const root = tempRoot();
    const long = { width: 3840, height: 2160, fps: 30 };
    const reel = { width: 1080, height: 1920, fps: 30 };
    writePipeline(root, "long", { output: long, export: { ...long, bitrate: 75 } });
    writePipeline(root, "reel", { output: reel, export: { ...reel, bitrate: 75 } });
    expect(migrateTemplateExportBitrates(root)).toBe(2);
    expect(readPipeline(root, "long").export?.bitrate).toBe(40);
    expect(readPipeline(root, "reel").export?.bitrate).toBe(12);
  });

  it("keeps a bitrate that the user typed", () => {
    const root = tempRoot();
    const size = { width: 3840, height: 2160, fps: 30 };
    writePipeline(root, "own", { output: size, export: { ...size, bitrate: 60 } });
    expect(migrateTemplateExportBitrates(root)).toBe(0);
    expect(readPipeline(root, "own").export?.bitrate).toBe(60);
  });

  it("leaves a lower bitrate alone", () => {
    const root = tempRoot();
    writePipeline(root, "fine", {
      output: { width: 1920, height: 1080, fps: 30 },
      export: { width: 1920, height: 1080, fps: 30, format: "mp4", bitrate: 10 },
    });
    expect(migrateTemplateExportBitrates(root)).toBe(0);
    expect(readPipeline(root, "fine").export?.bitrate).toBe(10);
  });

  it("skips templates without a complete export block", () => {
    const root = tempRoot();
    writePipeline(root, "starter", { output: { width: 1920, height: 1080, fps: 30 } });
    expect(migrateTemplateExportBitrates(root)).toBe(0);
    expect(readPipeline(root, "starter").export).toBeUndefined();
  });

  it("runs once and keeps later user choices", () => {
    const root = tempRoot();
    writePipeline(root, "old", {
      output: { width: 1920, height: 1080, fps: 30 },
      export: { width: 1920, height: 1080, fps: 30, format: "mp4", bitrate: 25 },
    });
    expect(migrateTemplateExportBitrates(root)).toBe(1);

    const file = path.join(root, "old", "pipeline.json");
    const pipeline = JSON.parse(fs.readFileSync(file, "utf8"));
    if (pipeline.export) pipeline.export.bitrate = 20; // the user picks something higher afterwards
    fs.writeFileSync(file, JSON.stringify(pipeline, null, 2), "utf8");

    expect(migrateTemplateExportBitrates(root)).toBe(0);
    expect(readPipeline(root, "old").export?.bitrate).toBe(20);
  });
});

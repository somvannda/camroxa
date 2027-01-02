import { describe, expect, it } from "vitest";
import type { PipelineBatchRecord } from "../../electron/services/database";
import type { PipelineQueueItem } from "../../electron/services/pipeline-queue";
import {
  SNAPSHOT_DONE_LIMIT,
  batchCounts,
  batchInfoFrom,
  buildSnapshot,
  capFinishedJobs,
  jobInfoFrom,
} from "../../electron/services/pipeline-snapshot";

function job(overrides: Partial<PipelineQueueItem> = {}): PipelineQueueItem {
  return {
    id: "job-1",
    batchId: "batch-1",
    branch: "long",
    templateId: "night-drive",
    audioPath: "C:/runs/1. Song.mp3",
    backgroundPath: "",
    logoPath: "",
    outputDir: "C:/runs/out",
    title: "Song",
    artist: "Artist",
    album: "Album",
    merge: false,
    status: "done",
    stage: "done",
    progress: 100,
    error: null,
    output: "C:/runs/out/1. Song.mp4",
    startedAt: 1,
    elapsedMs: 2,
    durationSec: 3,
    frames: 4,
    createdAt: 10,
    updatedAt: 11,
    ...overrides,
  };
}

function batch(overrides: Partial<PipelineBatchRecord> = {}): PipelineBatchRecord {
  return {
    batchId: "batch-1",
    outputDir: "C:/runs/out",
    merge: true,
    mergeName: null,
    mergedOutput: null,
    status: "done",
    error: null,
    createdAt: 10,
    updatedAt: 11,
    ...overrides,
  };
}

describe("pipeline snapshot", () => {
  it("keeps active, failed and cancelled rows but caps finished history", () => {
    const jobs = [
      ...Array.from({ length: 5 }, (_, index) =>
        job({ id: `done-${index}`, batchId: `old-${index}`, status: "done" }),
      ),
      job({ id: "failed", status: "failed" }),
      job({ id: "cancelled", status: "cancelled" }),
      job({ id: "rendering", status: "rendering" }),
    ];
    const kept = capFinishedJobs(jobs, 2);
    expect(kept.map((item) => item.id)).toEqual([
      "done-0",
      "done-1",
      "failed",
      "cancelled",
      "rendering",
    ]);
  });

  it("never hides a non-done row, even with a zero limit", () => {
    const kept = capFinishedJobs(
      [job({ status: "queued" }), job({ id: "failed", status: "failed" }), job({ id: "old", batchId: "old" })],
      0,
    );
    expect(kept.map((item) => item.id)).toEqual(["job-1", "failed"]);
  });

  it("caps a large finished history to the default limit", () => {
    const jobs = Array.from({ length: SNAPSHOT_DONE_LIMIT + 50 }, (_, index) =>
      job({ id: `done-${index}`, batchId: `old-${index}` }),
    );
    expect(capFinishedJobs(jobs)).toHaveLength(SNAPSHOT_DONE_LIMIT);
  });

  it("never shows half of a finished batch", () => {
    const jobs = Array.from({ length: 30 }, (_, index) =>
      job({ id: `done-${index}`, batchId: `run-${Math.floor(index / 10)}` }),
    );
    const kept = capFinishedJobs(jobs, 15);
    expect(kept).toHaveLength(20);
    expect(kept.some((item) => item.batchId === "run-2")).toBe(false);
  });

  it("counts every batch in one pass", () => {
    const counts = batchCounts([
      job({ id: "a", status: "done" }),
      job({ id: "b", status: "failed" }),
      job({ id: "c", status: "cancelled" }),
      job({ id: "d", status: "encoding" }),
      job({ id: "e", batchId: "batch-2", status: "queued" }),
    ]);
    expect(counts.get("batch-1")).toEqual({
      total: 4,
      done: 1,
      failed: 1,
      cancelled: 1,
      running: true,
    });
    expect(counts.get("batch-2")).toMatchObject({ total: 1, running: true });
  });

  it("builds batch info from precomputed counts and falls back to zeros", () => {
    const info = batchInfoFrom(batch(), {
      total: 3,
      done: 2,
      failed: 0,
      cancelled: 1,
      running: false,
    });
    expect(info).toMatchObject({ total: 3, done: 2, cancelled: 1, running: false });
    expect(batchInfoFrom(batch({ batchId: "empty" }), undefined)).toMatchObject({
      batchId: "empty",
      total: 0,
      done: 0,
      running: false,
    });
  });

  it("maps a queue row without touching the template file", () => {
    const info = jobInfoFrom(job(), "Night Drive");
    expect(info).toMatchObject({
      id: "job-1",
      templateName: "Night Drive",
      audioName: "1. Song.mp3",
      output: "C:/runs/out/1. Song.mp4",
    });
  });

  it("builds a snapshot from precomputed names and stays pure", () => {
    const jobs = [
      ...Array.from({ length: SNAPSHOT_DONE_LIMIT + 25 }, (_, index) =>
        job({
          id: `done-${index}`,
          batchId: `old-${index}`,
          status: "done",
        }),
      ),
      job({ id: "rendering", batchId: "batch-1", status: "rendering", templateId: "neon", progress: 40 }),
      job({ id: "failed", batchId: "batch-3", status: "failed", templateId: "not-installed" }),
    ];
    const batches = [
      batch(),
      batch({ batchId: "batch-2" }),
      batch({ batchId: "batch-3" }),
    ];
    const snapshot = buildSnapshot({
      queue: jobs,
      batches,
      templateNames: new Map([
        ["night-drive", "Night Drive"],
        ["neon", "Neon"],
      ]),
      running: true,
      error: null,
    });

    expect(snapshot.running).toBe(true);
    expect(snapshot.jobs).toHaveLength(SNAPSHOT_DONE_LIMIT + 2);
    expect(snapshot.jobs.filter((item) => item.status === "done")).toHaveLength(
      SNAPSHOT_DONE_LIMIT,
    );
    expect(snapshot.jobs.find((item) => item.id === "rendering")).toMatchObject({
      templateName: "Neon",
      progress: 40,
    });
    // A template that is no longer installed falls back to its id.
    expect(snapshot.jobs.find((item) => item.id === "failed")?.templateName).toBe(
      "not-installed",
    );
    // Batch counts come from the full queue, not from the capped payload.
    expect(snapshot.batches.find((item) => item.batchId === "batch-1")?.total).toBe(
      jobs.filter((item) => item.batchId === "batch-1").length,
    );
  });
});

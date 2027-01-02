import { describe, expect, it } from "vitest";
import { createDatabase } from "../../electron/services/database";
import {
  clearFinishedJobs,
  forgetClearedBatches,
  readClearedBatches,
  reconcileInterruptedMerges,
  enqueuePipelineJobs,
  listQueue,
  nextQueuedJob,
  reconcileInterruptedJobs,
  requeueInterruptedFailures,
  updateQueueJob,
  type PipelineQueueInput,
} from "../../electron/services/pipeline-queue";

function item(overrides: Partial<PipelineQueueInput> = {}): PipelineQueueInput {
  return {
    batchId: "batch-1",
    branch: "long",
    templateId: "night-drive",
    audioPath: "C:/runs/song-1.mp3",
    outputDir: "C:/runs/out",
    title: "Song",
    artist: "Artist",
    album: "Album",
    ...overrides,
  };
}

describe("pipeline queue", () => {
  it("enqueues and lists jobs in order", () => {
    const store = createDatabase(":memory:");
    const created = enqueuePipelineJobs(store, [
      item(),
      item({ audioPath: "C:/runs/song-2.mp3", branch: "reel" }),
    ]);
    expect(created).toHaveLength(2);
    const list = listQueue(store);
    expect(list.map((job) => job.audioPath)).toEqual([
      "C:/runs/song-1.mp3",
      "C:/runs/song-2.mp3",
    ]);
    expect(list[0]).toMatchObject({ status: "queued", stage: "queued", progress: 0 });
    store.close();
  });

  it("deduplicates identical work but allows a retry after failure", () => {
    const store = createDatabase(":memory:");
    const first = enqueuePipelineJobs(store, [item()]);
    expect(first).toHaveLength(1);
    expect(enqueuePipelineJobs(store, [item()])).toHaveLength(0);

    updateQueueJob(store, first[0].id, { status: "failed", stage: "render", error: "boom" });
    const retry = enqueuePipelineJobs(store, [item()]);
    expect(retry).toHaveLength(1);
    // Re-queued in place: a second row would keep the batch "failed" forever.
    expect(retry[0].id).toBe(first[0].id);
    expect(listQueue(store)).toHaveLength(1);
    expect(listQueue(store)[0]).toMatchObject({ status: "queued", error: null });
    store.close();
  });

  it("returns the next queued job and updates stage/progress", () => {
    const store = createDatabase(":memory:");
    const [job] = enqueuePipelineJobs(store, [item()]);
    expect(nextQueuedJob(store)?.id).toBe(job.id);
    updateQueueJob(store, job.id, { status: "rendering", stage: "rendering", progress: 12 });
    expect(nextQueuedJob(store)).toBeNull();
    expect(listQueue(store)[0]).toMatchObject({ status: "rendering", progress: 12 });
    store.close();
  });

  it("persists the reel highlight duration across listing, retries and malformed values", () => {
    const store = createDatabase(":memory:");
    const [job] = enqueuePipelineJobs(store, [
      item({ branch: "reel", reelDurationSec: 90 }),
    ]);
    expect(listQueue(store)[0]).toMatchObject({ reelDurationSec: 90 });
    updateQueueJob(store, job.id, { status: "failed", stage: "failed", error: "boom" });
    const [retry] = enqueuePipelineJobs(store, [
      item({ branch: "reel", reelDurationSec: 90 }),
    ]);
    expect(retry.id).toBe(job.id);
    expect(listQueue(store)[0]).toMatchObject({ status: "queued", reelDurationSec: 90 });

    const store2 = createDatabase(":memory:");
    enqueuePipelineJobs(store2, [item({ branch: "reel" })]);
    expect(listQueue(store2)[0].reelDurationSec).toBe(0);
    enqueuePipelineJobs(store2, [
      item({ branch: "reel", audioPath: "C:/runs/song-2.mp3", reelDurationSec: 900 }),
    ]);
    expect(
      listQueue(store2)
        .map((row) => row.reelDurationSec)
        .sort((left, right) => Number(left) - Number(right)),
    ).toEqual([0, 600]);
    store.close();
    store2.close();
  });

  it("keeps per-video render timing on the queue item", () => {
    const store = createDatabase(":memory:");
    const [job] = enqueuePipelineJobs(store, [item()]);
    expect(listQueue(store)[0]).toMatchObject({
      startedAt: null,
      elapsedMs: null,
      durationSec: null,
      frames: null,
    });
    updateQueueJob(store, job.id, {
      status: "done",
      startedAt: 1_000,
      elapsedMs: 892_000,
      durationSec: 267.2,
      frames: 8017,
    });
    expect(listQueue(store)[0]).toMatchObject({
      startedAt: 1_000,
      elapsedMs: 892_000,
      durationSec: 267.2,
      frames: 8017,
    });
    store.close();
  });

  it("clears finished runs as a whole and remembers them", () => {
    const store = createDatabase(":memory:");
    const jobs = enqueuePipelineJobs(store, [
      item({ batchId: "finished" }),
      item({ batchId: "finished", audioPath: "C:/runs/song-2.mp3" }),
      item({ batchId: "open" }),
      item({ batchId: "open", audioPath: "C:/runs/song-2.mp3" }),
    ]);
    updateQueueJob(store, jobs[0].id, { status: "done" });
    updateQueueJob(store, jobs[1].id, { status: "cancelled" });
    updateQueueJob(store, jobs[2].id, { status: "done" });
    updateQueueJob(store, jobs[3].id, { status: "failed" });
    expect(clearFinishedJobs(store)).toBe(2);
    // A half-cleared run would later merge only the tracks that were left.
    expect(listQueue(store).map((job) => job.batchId)).toEqual(["open", "open"]);
    expect(readClearedBatches(store)).toEqual(["finished"]);
    forgetClearedBatches(store, ["finished"]);
    expect(readClearedBatches(store)).toEqual([]);
    store.close();
  });

  it("frees a run whose merge was cut off by closing the app", () => {
    const store = createDatabase(":memory:");
    const batch = (batchId: string, status: string) =>
      store.upsertBatch({
        batchId,
        outputDir: "C:/runs",
        merge: true,
        mergeName: null,
        mergedOutput: null,
        status,
        error: null,
        createdAt: 1,
        updatedAt: 1,
      });
    batch("cut-off", "merging");
    batch("finished", "done");
    expect(reconcileInterruptedMerges(store)).toEqual(["cut-off"]);
    expect(store.getBatch("cut-off")).toMatchObject({ status: "failed" });
    expect(store.getBatch("finished")).toMatchObject({ status: "done", error: null });
    expect(reconcileInterruptedMerges(store)).toEqual([]);
    store.close();
  });

  it("keeps the merge flag on reel jobs when requested", () => {
    const store = createDatabase(":memory:");
    const [job] = enqueuePipelineJobs(store, [
      item({ branch: "reel", merge: true }),
    ]);
    expect(job.merge).toBe(true);
    expect(listQueue(store)[0].merge).toBe(true);
    store.close();
  });

  it("ignores malformed payloads", () => {
    const store = createDatabase(":memory:");
    store.createJob({
      id: "bad",
      batchId: "batch",
      status: "queued",
      stage: "queued",
      progress: 0,
      payload: "{}",
      error: null,
      createdAt: 0,
      updatedAt: 0,
    });
    expect(listQueue(store)).toEqual([]);
    store.close();
  });

  it("recovers rows interrupted by an app restart", () => {
    const store = createDatabase(":memory:");
    store.upsertBatch({
      batchId: "batch-1",
      outputDir: "C:/runs/out",
      merge: true,
      mergeName: null,
      mergedOutput: null,
      status: "running",
      error: null,
      createdAt: 0,
      updatedAt: 0,
    });
    const [job] = enqueuePipelineJobs(store, [item()]);
    updateQueueJob(store, job.id, { status: "encoding", stage: "encoding", progress: 60 });

    const recovered = reconcileInterruptedJobs(store);
    expect(recovered).toBe(1);
    const row = listQueue(store)[0];
    // Resume instead of losing a 5-20 minute render on a restart.
    expect(row.status).toBe("queued");
    expect(row.error).toMatch(/resumed after the app closed/i);
    expect(store.getBatch("batch-1")?.status).toBe("idle");
    store.close();
  });

  it("auto-retries failures caused by closing the app, but not real errors", () => {
    const store = createDatabase(":memory:");
    const [interrupted] = enqueuePipelineJobs(store, [item()]);
    updateQueueJob(store, interrupted.id, {
      status: "failed",
      stage: "failed",
      error: "The batch renderer was closed.",
    });
    expect(requeueInterruptedFailures(store)).toBe(1);
    const row = listQueue(store)[0];
    expect(row.status).toBe("queued");
    expect(row.error).toMatch(/^Auto-retry:/);
    // Already queued: a second pass must not duplicate work.
    expect(requeueInterruptedFailures(store)).toBe(0);

    updateQueueJob(store, interrupted.id, {
      status: "failed",
      stage: "failed",
      error: "The render is not a valid video (no video stream).",
    });
    expect(requeueInterruptedFailures(store)).toBe(0);
    expect(listQueue(store)[0].status).toBe("failed");
    store.close();
  });
});

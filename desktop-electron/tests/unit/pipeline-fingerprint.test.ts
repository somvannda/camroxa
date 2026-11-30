import { describe, expect, it } from "vitest";
import { pipelineFingerprint } from "../../src/features/progress/use-video-pipeline";
import type { PipelineSnapshot } from "../../electron/shared/types";

function snapshot(overrides: Partial<PipelineSnapshot> = {}): PipelineSnapshot {
  return {
    running: false,
    error: null,
    jobs: [
      {
        id: "job-1",
        batchId: "batch-1:long",
        branch: "long",
        templateId: "night-drive",
        templateName: "Night Drive",
        audioPath: "C:/runs/1.mp3",
        audioName: "1.mp3",
        title: "Song",
        artist: "Artist",
        album: "Album",
        outputDir: "C:/runs/out",
        backgroundPath: "",
        status: "done",
        stage: "done",
        progress: 100,
        error: null,
        output: "C:/runs/out/1.mp4",
        startedAt: 1,
        elapsedMs: 2,
        durationSec: 3,
        frames: 4,
        merge: false,
        createdAt: 5,
        updatedAt: 6,
      },
    ],
    batches: [
      {
        batchId: "batch-1:long",
        outputDir: "C:/runs/out",
        merge: false,
        mergedOutput: null,
        status: "done",
        error: null,
        total: 1,
        done: 1,
        failed: 0,
        cancelled: 0,
        running: false,
        createdAt: 5,
        updatedAt: 6,
      },
    ],
    ...overrides,
  };
}

describe("pipeline fingerprint", () => {
  it("is stable for identical content in a fresh object", () => {
    expect(pipelineFingerprint(snapshot())).toBe(pipelineFingerprint(snapshot()));
  });

  it("changes when a job's progress moves", () => {
    const next = snapshot();
    next.jobs = [{ ...next.jobs[0], progress: 42, status: "rendering" }];
    expect(pipelineFingerprint(next)).not.toBe(pipelineFingerprint(snapshot()));
  });

  it("changes when the runner starts or stops", () => {
    expect(pipelineFingerprint(snapshot({ running: true }))).not.toBe(
      pipelineFingerprint(snapshot()),
    );
  });

  it("changes when a batch merges", () => {
    const next = snapshot();
    next.batches = [{ ...next.batches[0], mergedOutput: "C:/runs/out/album.mp4", updatedAt: 9 }];
    expect(pipelineFingerprint(next)).not.toBe(pipelineFingerprint(snapshot()));
  });

  it("changes when auto-video status or the queue error moves", () => {
    const auto = {
      running: true,
      state: "rendering" as const,
      message: "Rendering queued videos.",
      lastPollAt: 1,
    };
    expect(pipelineFingerprint(snapshot({ auto }))).not.toBe(pipelineFingerprint(snapshot()));
    expect(pipelineFingerprint(snapshot({ error: "boom" }))).not.toBe(
      pipelineFingerprint(snapshot()),
    );
  });
});

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { createDatabase } from "../../electron/services/database";
import {
  enqueuePipelineJobs,
  listQueue,
  retryableJobs,
  updateQueueJob,
  type PipelineQueueInput,
} from "../../electron/services/pipeline-queue";
import {
  PipelineRunner,
  createProgressThrottle,
  deriveBatchStatus,
  queueProgressFor,
  queueStageFor,
  type PipelineOrchestratorDeps,
  type PipelineRenderInput,
} from "../../electron/services/pipeline-orchestrator";
import { PipelineCancelledError } from "../../electron/services/pipeline-batch";
import { buildPipelineTemplate } from "../../electron/services/pipeline-templates";

const root = fs.mkdtempSync(path.join(os.tmpdir(), "camxora-pipeline-orch-"));
afterAll(() => {
  fs.rmSync(root, { recursive: true, force: true });
});

const snapshot = {
  project: { name: "Orchestrator template", width: 320, height: 180, fps: 30, duration: 2 },
  nodes: [],
};

function templateSource(id = "template-a") {
  return {
    id,
    name: "Orchestrator template",
    projectJson: JSON.stringify(snapshot),
    pipeline: buildPipelineTemplate({
      name: "Orchestrator template",
      snapshot,
      bindings: { audio: { mode: "replace" } },
    }),
  };
}

const reelSnapshot = {
  project: { name: "Reel template", width: 180, height: 320, fps: 30, duration: 2 },
  nodes: [],
};

function reelTemplateSource(id = "reel-template") {
  return {
    id,
    name: "Reel template",
    projectJson: JSON.stringify(reelSnapshot),
    pipeline: buildPipelineTemplate({
      name: "Reel template",
      snapshot: reelSnapshot,
      kind: "reel",
      bindings: { audio: { mode: "replace" } },
    }),
  };
}

function item(overrides: Partial<PipelineQueueInput> = {}): PipelineQueueInput {
  return {
    batchId: "batch-1",
    branch: "long",
    templateId: "template-a",
    audioPath: path.join(root, "song-1.mp3"),
    outputDir: root,
    title: "Song One",
    ...overrides,
  };
}

function baseDeps(overrides: Partial<PipelineOrchestratorDeps> = {}): PipelineOrchestratorDeps {
  return {
    store: createDatabase(":memory:"),
    readTemplate: () => templateSource(),
    probeDuration: async () => 2,
    probeMedia: async () => ({ durationSec: 2, width: 320, height: 180, videoCodec: "h264" }),
    render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    ...overrides,
  };
}

function seedBatch(
  deps: PipelineOrchestratorDeps,
  batchId: string,
  merge: boolean,
): void {
  deps.store.upsertBatch({
    batchId,
    outputDir: root,
    merge,
    mergeName: null,
    mergedOutput: null,
    status: "idle",
    error: null,
    createdAt: 0,
    updatedAt: 0,
  });
}

describe("pipeline orchestration helpers", () => {
  it("maps exporter stages to queue stages and percentages", () => {
    expect(queueStageFor("rendering frames")).toBe("rendering");
    expect(queueStageFor("encoding video")).toBe("encoding");
    expect(queueStageFor("muxing audio")).toBe("encoding");
    expect(queueStageFor("joining segments")).toBe("encoding");

    expect(queueProgressFor(0, 60, "rendering frames")).toBe(0);
    expect(queueProgressFor(60, 60, "rendering frames")).toBe(85);
    expect(queueProgressFor(60, 60, "muxing audio")).toBe(99);
    expect(queueProgressFor(60, 60, "loading ffmpeg core")).toBe(85);
  });

  it("throttles progress writes and never repeats a percentage", () => {
    let clock = 0;
    const throttle = createProgressThrottle(500, () => clock);
    expect(throttle.shouldWrite(10)).toBe(true);
    clock = 100;
    expect(throttle.shouldWrite(20)).toBe(false);
    clock = 600;
    expect(throttle.shouldWrite(20)).toBe(true);
    clock = 1200;
    expect(throttle.shouldWrite(20)).toBe(false);
    expect(throttle.shouldWrite(20, true)).toBe(true);
  });

  it("derives a batch status from its rows", () => {
    expect(deriveBatchStatus([], false)).toBe("idle");
    expect(deriveBatchStatus([{ status: "queued" }], false)).toBe("running");
    expect(deriveBatchStatus([{ status: "done" }, { status: "rendering" }], false)).toBe("running");
    expect(deriveBatchStatus([{ status: "done" }, { status: "failed" }], false)).toBe("failed");
    expect(deriveBatchStatus([{ status: "cancelled" }], false)).toBe("cancelled");
    expect(deriveBatchStatus([{ status: "done" }], true)).toBe("merging");
  });
});

describe("pipeline orchestrator", () => {
  it("renders every queued row through the injected port", async () => {
    const rendered: string[] = [];
    const stages = new Set<string>();
    const deps = baseDeps({
      render: async (input) => {
        rendered.push(input.job.title);
        input.onProgress?.({ percent: 40, stage: "rendering" });
        input.onProgress?.({ percent: 92, stage: "encoding" });
        return { output: path.join(root, `${input.outputName}.mp4`) };
      },
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [item(), item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" })]);
    const runner = new PipelineRunner({
      ...deps,
      onEvent: (event) => stages.add(event.reason),
    });

    const summary = await runner.run();
    expect(summary).toMatchObject({ done: 2, failed: 0, cancelled: 0 });
    expect(rendered).toEqual(["Song One", "Song Two"]);
    const rows = listQueue(deps.store);
    expect(rows.every((row) => row.status === "done")).toBe(true);
    expect(rows.every((row) => Boolean(row.output))).toBe(true);
    expect(stages.has("started")).toBe(true);
    expect(stages.has("done")).toBe(true);
    deps.store.close();
  });

  it("fails one row with a specific error and renders the next", async () => {
    const deps = baseDeps({
      readTemplate: (id) => {
        if (id === "missing") throw new Error("That video template does not exist.");
        return templateSource();
      },
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [
      item({ templateId: "missing", title: "Song One" }),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);

    const summary = await new PipelineRunner(deps).run();
    expect(summary).toMatchObject({ done: 1, failed: 1 });
    const rows = listQueue(deps.store);
    const failed = rows.find((row) => row.status === "failed");
    expect(failed?.error).toMatch(/does not exist/);
    expect(rows.find((row) => row.status === "done")?.output).toBeTruthy();
    deps.store.close();
  });

  it("cuts a reel highlight excerpt, forces the duration and cleans up the clip", async () => {
    const clipPath = path.join(root, "reel-clip.wav");
    const requests: number[] = [];
    const rendered: PipelineRenderInput[] = [];
    let cleanups = 0;
    const deps = baseDeps({
      readTemplate: () => reelTemplateSource(),
      probeDuration: async () => 150,
      probeMedia: async () => ({
        durationSec: 30,
        width: 180,
        height: 320,
        videoCodec: "h264",
      }),
      prepareReelAudio: async (job, _audioPath, requested) => {
        expect(job.branch).toBe("reel");
        requests.push(requested);
        return {
          audioPath: clipPath,
          clipStartSec: 64,
          clipDurationSec: 30,
          cleanup: () => {
            cleanups += 1;
          },
        };
      },
      render: async (input) => {
        rendered.push(input);
        return { output: path.join(root, `${input.outputName}.mp4`) };
      },
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [
      item({ branch: "reel", templateId: "reel-template", reelDurationSec: 30 }),
    ]);

    const summary = await new PipelineRunner(deps).run();
    expect(summary).toMatchObject({ done: 1, failed: 0 });
    expect(requests).toEqual([30]);
    expect(rendered[0]?.audioPath).toBe(clipPath);
    expect(rendered[0]?.plan.durationSec).toBe(30);
    expect(rendered[0]?.plan.settings.end).toBe(30);
    expect(cleanups).toBe(1);
    expect(listQueue(deps.store)[0]).toMatchObject({
      status: "done",
      reelDurationSec: 30,
      durationSec: 30,
    });
    deps.store.close();
  });

  it("renders the full song for a reel with duration 0 even when the template has a fixed length", async () => {
    const source = reelTemplateSource();
    let prepared = 0;
    const rendered: PipelineRenderInput[] = [];
    const deps = baseDeps({
      readTemplate: () => ({
        ...source,
        pipeline: { ...source.pipeline, duration: { mode: "fixed", seconds: 18 } },
      }),
      probeDuration: async () => 95,
      probeMedia: async () => ({
        durationSec: 95,
        width: 180,
        height: 320,
        videoCodec: "h264",
      }),
      prepareReelAudio: async () => {
        prepared += 1;
        return null;
      },
      render: async (input) => {
        rendered.push(input);
        return { output: path.join(root, `${input.outputName}.mp4`) };
      },
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [
      item({ branch: "reel", templateId: "reel-template", reelDurationSec: 0 }),
    ]);

    const summary = await new PipelineRunner(deps).run();
    expect(summary).toMatchObject({ done: 1, failed: 0 });
    expect(prepared).toBe(0);
    expect(rendered[0]?.audioPath).toBe(path.join(root, "song-1.mp3"));
    expect(rendered[0]?.plan.durationSec).toBe(95);
    expect(rendered[0]?.plan.settings.end).toBe(95);
    deps.store.close();
  });

  it("rejects a reel whose rendered length or resolution does not match the plan", async () => {
    const deps = baseDeps({
      readTemplate: () => reelTemplateSource(),
      probeDuration: async () => 120,
      probeMedia: async () => ({
        durationSec: 60,
        width: 180,
        height: 320,
        videoCodec: "h264",
      }),
      prepareReelAudio: async () => ({
        audioPath: path.join(root, "reel-clip.wav"),
        clipDurationSec: 30,
      }),
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [
      item({ branch: "reel", templateId: "reel-template", reelDurationSec: 30 }),
    ]);
    const summary = await new PipelineRunner(deps).run();
    expect(summary.failed).toBe(1);
    expect(listQueue(deps.store)[0].error).toMatch(/expected 30\.0s/i);
    deps.store.close();

    const wrongSize = baseDeps({
      readTemplate: () => reelTemplateSource(),
      probeDuration: async () => 120,
      probeMedia: async () => ({
        durationSec: 30,
        width: 320,
        height: 180,
        videoCodec: "h264",
      }),
      prepareReelAudio: async () => ({
        audioPath: path.join(root, "reel-clip.wav"),
        clipDurationSec: 30,
      }),
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(wrongSize, "batch-1", false);
    enqueuePipelineJobs(wrongSize.store, [
      item({ branch: "reel", templateId: "reel-template", reelDurationSec: 30 }),
    ]);
    const second = await new PipelineRunner(wrongSize).run();
    expect(second.failed).toBe(1);
    expect(listQueue(wrongSize.store)[0].error).toMatch(/expected 180x320/i);
    wrongSize.store.close();
  });

  it("rejects a render that ffprobe cannot validate", async () => {
    const deps = baseDeps({
      probeMedia: async () => ({ durationSec: 0, width: null, height: null, videoCodec: null }),
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [item()]);
    const summary = await new PipelineRunner(deps).run();
    expect(summary.failed).toBe(1);
    expect(listQueue(deps.store)[0].status).toBe("failed");
    expect(listQueue(deps.store)[0].error).toMatch(/not a valid video/i);
    deps.store.close();
  });

  it("cancels the in-flight render and records the row as cancelled", async () => {
    let release: (() => void) | null = null;
    let notifyStarted: (() => void) | null = null;
    const started = new Promise<void>((resolve) => {
      notifyStarted = resolve;
    });
    const deps = baseDeps({
      render: async (input) => {
        input.registerCancel?.(() => release?.());
        notifyStarted?.();
        await new Promise<void>((done) => {
          release = done;
        });
        throw new PipelineCancelledError();
      },
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [item()]);
    const runner = new PipelineRunner(deps);
    const runPromise = runner.run();

    await started;
    runner.cancel();
    const summary = await runPromise;
    expect(summary).toMatchObject({ cancelled: 1, done: 0 });
    const row = listQueue(deps.store)[0];
    expect(row.status).toBe("cancelled");
    expect(row.output).toBeNull();
    deps.store.close();
  });

  it("merges only when the batch asks for it", async () => {
    const merges: Array<{ inputs: string[]; output: string }> = [];
    const deps = baseDeps({
      merge: async (inputs, output) => {
        merges.push({ inputs, output });
        return { output };
      },
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "batch-1", true);
    enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);

    const summary = await new PipelineRunner(deps).run();
    expect(merges).toHaveLength(1);
    expect(merges[0].inputs).toHaveLength(2);
    expect(merges[0].output.startsWith(root)).toBe(true);
    expect(summary.merged).toHaveLength(1);
    const batch = deps.store.getBatch("batch-1");
    expect(batch?.mergedOutput).toBe(merges[0].output);
    deps.store.close();
  });

  it("merges reel batches when Merge Video (9:16) is requested", async () => {
    const mergeCalls: string[][] = [];
    const deps = baseDeps({
      readTemplate: () => reelTemplateSource(),
      probeMedia: async () => ({
        durationSec: 2,
        width: 180,
        height: 320,
        videoCodec: "h264",
      }),
      merge: async (inputs, output) => {
        mergeCalls.push([...inputs]);
        return { output };
      },
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "reel-batch", true);
    enqueuePipelineJobs(deps.store, [
      item({ batchId: "reel-batch", branch: "reel", templateId: "reel-template", merge: true }),
      item({
        batchId: "reel-batch",
        branch: "reel",
        templateId: "reel-template",
        audioPath: path.join(root, "song-2.mp3"),
        title: "Song Two",
        merge: true,
      }),
    ]);
    const runner = new PipelineRunner(deps);
    const summary = await runner.run();
    expect(summary.done).toBe(2);
    expect(summary.merged).toHaveLength(1);
    expect(mergeCalls).toHaveLength(1);
    expect(mergeCalls[0]).toHaveLength(2);
    expect(deps.store.getBatch("reel-batch")?.mergedOutput).toBeTruthy();
    deps.store.close();
  });

  it("refuses to auto-merge a batch that mixes 16:9 and 9:16 rows", async () => {
    let mergeCalls = 0;
    const deps = baseDeps({
      readTemplate: (id) =>
        id === "reel-template" ? reelTemplateSource() : templateSource(id),
      probeMedia: async (filePath) =>
        filePath.includes("Reel Song")
          ? { durationSec: 2, width: 180, height: 320, videoCodec: "h264" }
          : { durationSec: 2, width: 320, height: 180, videoCodec: "h264" },
      merge: async (_inputs, output) => {
        mergeCalls += 1;
        return { output };
      },
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "mixed-batch", true);
    enqueuePipelineJobs(deps.store, [
      item({ batchId: "mixed-batch", branch: "long", templateId: "template-a", merge: true, title: "Long Song" }),
      item({
        batchId: "mixed-batch",
        branch: "reel",
        templateId: "reel-template",
        audioPath: path.join(root, "song-2.mp3"),
        title: "Reel Song",
        merge: true,
      }),
    ]);
    const runner = new PipelineRunner(deps);
    const summary = await runner.run();
    expect(summary.done).toBe(2);
    expect(summary.merged).toHaveLength(0);
    expect(mergeCalls).toBe(0);
    expect(deps.store.getBatch("mixed-batch")?.mergedOutput).toBeNull();
    deps.store.close();
  });

  it("does not merge a batch that did not request it", async () => {
    let calls = 0;
    const deps = baseDeps({
      merge: async (_inputs, output) => {
        calls += 1;
        return { output };
      },
      render: async (input) => ({ output: path.join(root, `${input.outputName}.mp4`) }),
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);
    await new PipelineRunner(deps).run();
    expect(calls).toBe(0);
    deps.store.close();
  });

  it("does not merge a batch with a failed render, and explains why", async () => {
    let mergeCalls = 0;
    const deps = baseDeps({
      merge: async (_inputs, output) => {
        mergeCalls += 1;
        return { output };
      },
      render: async (input) => {
        if (input.job.title === "Song Two") throw new Error("The batch renderer was closed.");
        return { output: path.join(root, `${input.outputName}.mp4`) };
      },
    });
    seedBatch(deps, "batch-1", true);
    enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);

    await new PipelineRunner(deps).run();
    expect(mergeCalls).toBe(0);
    const batch = deps.store.getBatch("batch-1");
    expect(batch?.status).toBe("failed");
    expect(batch?.error).toMatch(/Merge skipped: 1 of 2 renders failed/);
    deps.store.close();
  });

  it("merges every completed track after retrying only the failed one", async () => {
    const merges: string[][] = [];
    let failOnce = true;
    const deps = baseDeps({
      merge: async (inputs, output) => {
        merges.push([...inputs]);
        return { output };
      },
      render: async (input) => {
        if (input.job.title === "Song Two" && failOnce) {
          failOnce = false;
          throw new Error("The batch renderer was closed.");
        }
        return { output: path.join(root, `${input.outputName}.mp4`) };
      },
    });
    seedBatch(deps, "batch-1", true);
    enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
      item({ audioPath: path.join(root, "song-3.mp3"), title: "Song Three" }),
    ]);

    await new PipelineRunner(deps).run();
    expect(merges).toHaveLength(0);

    const failed = retryableJobs(deps.store, "batch-1");
    expect(failed).toHaveLength(1);
    const requeued = enqueuePipelineJobs(
      deps.store,
      failed.map((job) => ({
        batchId: job.batchId,
        branch: job.branch,
        templateId: job.templateId,
        audioPath: job.audioPath,
        outputDir: job.outputDir,
        title: job.title,
        artist: job.artist,
        album: job.album,
      })),
    );
    // Retry updates the same row; a duplicate would keep the old row failed.
    expect(requeued[0].id).toBe(failed[0].id);

    await new PipelineRunner(deps).run();
    expect(merges).toHaveLength(1);
    expect(merges[0]).toHaveLength(3);
    deps.store.close();
  });

  it("merges a completed batch on demand even when auto-merge is off", async () => {
    const merges: string[][] = [];
    const deps = baseDeps({
      merge: async (inputs, output) => {
        merges.push([...inputs]);
        return { output };
      },
    });
    seedBatch(deps, "batch-1", false);
    const [first, second] = enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);
    updateQueueJob(deps.store, first.id, {
      status: "done",
      stage: "done",
      progress: 100,
      output: path.join(root, "one.mp4"),
    });
    updateQueueJob(deps.store, second.id, {
      status: "done",
      stage: "done",
      progress: 100,
      output: path.join(root, "two.mp4"),
    });

    const result = await new PipelineRunner(deps).mergeCompleted("batch-1");
    expect(result.output).toBeTruthy();
    expect(result.message).toBeNull();
    expect(merges[0]).toHaveLength(2);
    expect(deps.store.getBatch("batch-1")?.mergedOutput).toBe(result.output);
    deps.store.close();
  });

  it("refuses an explicit merge while a track is still failed", async () => {
    let mergeCalls = 0;
    const deps = baseDeps({
      merge: async (_inputs, output) => {
        mergeCalls += 1;
        return { output };
      },
    });
    seedBatch(deps, "batch-1", false);
    const [first, second] = enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);
    updateQueueJob(deps.store, first.id, {
      status: "done",
      stage: "done",
      progress: 100,
      output: path.join(root, "one.mp4"),
    });
    updateQueueJob(deps.store, second.id, {
      status: "failed",
      stage: "failed",
      error: "The batch renderer was closed.",
    });

    const result = await new PipelineRunner(deps).mergeCompleted("batch-1");
    expect(result.output).toBe("");
    expect(result.message).toMatch(/Merge skipped: 1 of 2 renders failed/);
    expect(mergeCalls).toBe(0);
    deps.store.close();
  });

  it("retries only the failed rows", async () => {
    let attempt = 0;
    const deps = baseDeps({
      render: async (input) => {
        attempt += 1;
        if (input.job.title === "Song One" && attempt === 1) throw new Error("decoder failed");
        return { output: path.join(root, `${input.outputName}.mp4`) };
      },
    });
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [
      item({ title: "Song One" }),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);
    await new PipelineRunner(deps).run();

    const retryable = retryableJobs(deps.store, "batch-1");
    expect(retryable).toHaveLength(1);
    expect(retryable[0].title).toBe("Song One");

    enqueuePipelineJobs(
      deps.store,
      retryable.map((job) => ({
        batchId: job.batchId,
        branch: job.branch,
        templateId: job.templateId,
        audioPath: job.audioPath,
        outputDir: job.outputDir,
        title: job.title,
        merge: job.merge,
      })),
    );
    // A retry must not re-render the row that already succeeded.
    const summary = await new PipelineRunner(deps).run();
    expect(summary).toMatchObject({ done: 1, failed: 0 });
    expect(attempt).toBe(3);
    deps.store.close();
  });
});

describe("regenerate while rendering and large albums", () => {
  it("starts the current track over without touching the rest of the queue", async () => {
    const deps = baseDeps();
    enqueuePipelineJobs(deps.store, [
      item(),
      item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
    ]);
    const attempts: string[] = [];
    let cancelRender: (() => void) | null = null;
    const holder: { runner?: PipelineRunner } = {};
    deps.render = async (input: PipelineRenderInput) => {
      attempts.push(input.outputName);
      if (attempts.length === 1) {
        await new Promise<void>((resolve) => {
          cancelRender = resolve;
          input.registerCancel?.(() => cancelRender?.());
          queueMicrotask(() => {
            const active = listQueue(deps.store).find((job) => job.status === "rendering");
            expect(holder.runner?.restartCurrent([active?.id ?? ""])).toBe(active?.id);
          });
        });
        throw new PipelineCancelledError();
      }
      return { output: path.join(root, `${input.outputName}.mp4`) };
    };
    holder.runner = new PipelineRunner(deps);
    const summary = await holder.runner.run();
    expect(summary).toMatchObject({ done: 2, cancelled: 0, failed: 0, stopped: false });
    expect(attempts).toHaveLength(3);
    expect(listQueue(deps.store).every((job) => job.status === "done")).toBe(true);
  });

  it("renders and finishes a batch queued while another one runs", async () => {
    const deps = baseDeps();
    seedBatch(deps, "batch-1", false);
    enqueuePipelineJobs(deps.store, [item()]);
    let added = false;
    deps.render = async (input) => {
      if (!added) {
        added = true;
        seedBatch(deps, "batch-2", false);
        enqueuePipelineJobs(deps.store, [item({ batchId: "batch-2" })]);
      }
      return { output: path.join(root, `${input.outputName}.mp4`) };
    };
    await new PipelineRunner(deps).run();
    expect(deps.store.getBatch("batch-2")?.status).toBe("done");
  });

  it("warns once, before rendering, when the merged video will pass 10 GB", async () => {
    const alerts: Array<{ bytes: number; final: boolean }> = [];
    const order: string[] = [];
    const run = async (seconds: number) => {
      const deps = baseDeps({
        probeDuration: async () => seconds,
        onLargeMerge: (alert) => {
          order.push("alert");
          alerts.push(alert);
        },
        merge: async (_inputs, output) => ({ output }),
      });
      const render = deps.render;
      deps.render = async (input) => {
        order.push("render");
        return render(input);
      };
      seedBatch(deps, "batch-1", true);
      enqueuePipelineJobs(deps.store, [
        item(),
        item({ audioPath: path.join(root, "song-2.mp3"), title: "Song Two" }),
      ]);
      await new PipelineRunner(deps).run();
    };
    await run(200);
    expect(alerts).toHaveLength(0);
    order.length = 0;
    await run(20_000);
    expect(alerts).toHaveLength(1);
    expect(alerts[0].final).toBe(false);
    expect(alerts[0].bytes).toBeGreaterThan(10 * 1024 ** 3);
    expect(order).toEqual(["alert", "render", "render"]);
  });
});

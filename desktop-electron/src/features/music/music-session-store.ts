import { create } from "zustand";
import { apiRequest, errorMessage } from "../../lib/api";
import { useSessionStore } from "../../store/session";
import {
  planBatchSlots,
  simpleModeIgnoredMessage,
  submitBatchSlots,
  type BatchPlanInput,
} from "./music-batches";
import {
  batchStatusText,
  createBatchesSummary,
  inclusiveDaySpan,
  isTerminalBatchStatus,
} from "./music-format";
import type { BatchStatusResponse } from "./music-types";

export const SESSION_POLL_MS = 2500;
/** Status requests per tick; longer runs take turns instead of flooding the API. */
export const SESSION_POLL_BATCHES = 6;

export interface SessionBatch {
  id: string;
  label: string;
  /** Raw server status, e.g. "completed". */
  status: string;
  text: string;
}

export interface SessionRun {
  submitting: boolean;
  batches: SessionBatch[];
  /** What the last submission did; `problem` marks it as needing attention. */
  message: string;
  problem: boolean;
}

interface MusicSessionState {
  /** Keyed by preset id. Kept outside the page, so runs survive navigation. */
  runs: Record<string, SessionRun>;
  start: (presetId: string, input: BatchPlanInput) => Promise<void>;
  reset: () => void;
}

const IDLE_RUN: SessionRun = { submitting: false, batches: [], message: "", problem: false };

let timer: ReturnType<typeof setInterval> | null = null;
let polling = false;
let cursor = 0;
/** Bumped on sign-out: work started for the previous account stops there. */
let epoch = 0;
const ensuredDirs = new Set<string>();

export function activeBatches(run: SessionRun | undefined): SessionBatch[] {
  return (run?.batches ?? []).filter((batch) => !isTerminalBatchStatus(batch.status));
}

export const useMusicSessionStore = create<MusicSessionState>((set, get) => {
  const patchRun = (presetId: string, update: (run: SessionRun) => Partial<SessionRun>) =>
    set((state) => {
      const run = state.runs[presetId] ?? IDLE_RUN;
      return { runs: { ...state.runs, [presetId]: { ...run, ...update(run) } } };
    });

  const stopPolling = () => {
    if (timer !== null) clearInterval(timer);
    timer = null;
  };

  const pollOne = async (presetId: string, batchId: string, started: number) => {
    try {
      const status = await apiRequest<BatchStatusResponse>({
        method: "GET",
        path: `/batches/${batchId}`,
      });
      if (started !== epoch) return;
      for (const dir of [status.ok_run_dir, status.alt_run_dir]) {
        if (!dir || ensuredDirs.has(dir)) continue;
        const result = await window.camxora.files.ensureDir(dir).catch(() => null);
        if (result?.ok) ensuredDirs.add(dir);
      }
      if (started !== epoch) return;
      patchRun(presetId, (run) => ({
        batches: run.batches.map((batch) =>
          batch.id === batchId
            ? { ...batch, status: status.status, text: batchStatusText(status) }
            : batch,
        ),
      }));
    } catch {
      // A poll error keeps the last status, as for a single Generate run.
    }
  };

  const poll = async () => {
    if (polling) return;
    const targets = Object.entries(get().runs).flatMap(([presetId, run]) =>
      activeBatches(run).map((batch) => ({ presetId, batchId: batch.id })),
    );
    if (targets.length === 0) {
      const submitting = Object.values(get().runs).some((run) => run.submitting);
      if (!submitting) stopPolling();
      return;
    }
    polling = true;
    const started = epoch;
    try {
      const turn = Array.from(
        { length: Math.min(SESSION_POLL_BATCHES, targets.length) },
        (_, index) => targets[(cursor + index) % targets.length],
      );
      cursor = (cursor + turn.length) % targets.length;
      await Promise.all(turn.map((item) => pollOne(item.presetId, item.batchId, started)));
    } finally {
      polling = false;
    }
  };

  return {
    runs: {},

    start: async (presetId, input) => {
      if (get().runs[presetId]?.submitting) return;
      const started = epoch;
      patchRun(presetId, (run) => ({
        submitting: true,
        message: "",
        problem: false,
        // Earlier batches that still run stay visible next to the new ones.
        batches: activeBatches(run),
      }));
      if (timer === null) timer = setInterval(() => void poll(), SESSION_POLL_MS);
      const folderErrors: string[] = [];
      let message = "";
      let problem = false;
      try {
        const outcome = await submitBatchSlots(await planBatchSlots(input), {
          dayCount: inclusiveDaySpan(input.fromDate, input.toDate) ?? 0,
          pairCount: input.primary.length,
          simpleMode: input.simpleMode,
          shouldContinue: () => started === epoch,
          onFolderError: (text) => folderErrors.push(text),
          onCreated: (slot, response) => {
            if (started !== epoch) return;
            patchRun(presetId, (run) => ({
              batches: [
                ...run.batches,
                {
                  id: response.batch_id,
                  label: `${slot.date} · ${slot.okName} ↔ ${slot.altName}`,
                  status: response.status || "queued",
                  text: "queued",
                },
              ],
            }));
          },
        });
        const reasons = [...new Set(outcome.failed.map((slot) => slot.message))];
        message = [
          createBatchesSummary(outcome),
          ...reasons,
          ...(outcome.simpleIgnored > 0 ? [simpleModeIgnoredMessage(outcome.simpleIgnored)] : []),
          ...folderErrors,
        ].join(" ");
        problem =
          outcome.created.length === 0 ||
          reasons.length > 0 ||
          outcome.simpleIgnored > 0 ||
          folderErrors.length > 0;
      } catch (cause) {
        message = errorMessage(cause);
        problem = true;
      }
      if (started !== epoch) return;
      patchRun(presetId, () => ({ submitting: false, message, problem }));
    },

    reset: () => {
      epoch += 1;
      cursor = 0;
      ensuredDirs.clear();
      stopPolling();
      set({ runs: {} });
    },
  };
});

useSessionStore.subscribe((state, previous) => {
  if (state.status === "anonymous" && previous.status !== "anonymous") {
    useMusicSessionStore.getState().reset();
  }
});

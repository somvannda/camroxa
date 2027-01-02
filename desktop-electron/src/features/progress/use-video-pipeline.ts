import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "../../components/toast-store";
import type { PipelineSnapshot } from "../../../electron/shared/types";

export interface ForceRequest {
  mode: "force" | "repair" | "single";
  batchId?: string;
  jobIds?: string[];
  /** The Progress row; lets a run without a local queue render again. */
  row?: { batchId: string; profileId: string; role: string };
}

export interface VideoPipelineHandle {
  snapshot: PipelineSnapshot | null;
  loading: boolean;
  error: string | null;
  busy: boolean;
  refresh: () => Promise<void>;
  cancel: (jobIds?: string[]) => Promise<boolean>;
  start: () => Promise<boolean>;
  retry: (batchId?: string) => Promise<boolean>;
  /** Explicit album merge; resolves with the output path. */
  merge: (batchId: string) => Promise<string>;
  /** Rejects with the reason, so a refused request is never silent. */
  force: (request: ForceRequest) => Promise<{ enqueued: number; waiting: boolean }>;
  deleteExternal: (externalBatchId: string) => Promise<boolean>;
  clear: () => Promise<boolean>;
  reveal: (filePath: string) => Promise<boolean>;
}

const RUNNING_POLL_MS = 1_500;
const IDLE_POLL_MS = 8_000;

/**
 * Cheap content key for a snapshot. A render tick fires `pipeline:changed`
 * about twice a second while the page also polls, so most reads return exactly
 * the rows already on screen; skipping those keeps the table from re-rendering
 * (and re-filtering every row) for no reason.
 */
export function pipelineFingerprint(snapshot: PipelineSnapshot): string {
  const parts: string[] = [
    snapshot.running ? "1" : "0",
    snapshot.error ?? "",
    snapshot.auto
      ? `${snapshot.auto.state}|${snapshot.auto.batchId ?? ""}|${snapshot.auto.branch ?? ""}|${snapshot.auto.message}`
      : "",
  ];
  for (const job of snapshot.jobs) {
    parts.push(
      `${job.id}:${job.status}:${job.stage}:${job.progress}:${job.output ?? ""}:${
        job.error ?? ""
      }:${job.updatedAt}`,
    );
  }
  for (const batch of snapshot.batches) {
    parts.push(`b:${batch.batchId}:${batch.status}:${batch.mergedOutput ?? ""}:${batch.updatedAt}`);
  }
  return parts.join("\u0000");
}

/**
 * The durable pipeline queue, read through IPC.
 *
 * The queue lives in SQLite, so leaving `/progress` and coming back shows the
 * same rows. `pipeline:changed` wakes the view immediately; a slow poll keeps
 * the rows honest if an event is missed. Reads are single-flight and coalesce:
 * a burst of events causes at most one follow-up read, never a stack of them.
 */
export function useVideoPipeline(): VideoPipelineHandle {
  const [snapshot, setSnapshot] = useState<PipelineSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const mounted = useRef(true);
  const inFlight = useRef(false);
  const queued = useRef(false);
  const fingerprint = useRef("");
  const running = snapshot?.running === true;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const read = useCallback(async () => {
    const response = await window.camxora.pipeline.list();
    if (!mounted.current) return;
    if (!response.ok) {
      setError(response.error.message);
      return;
    }
    setError(null);
    const next = pipelineFingerprint(response.data);
    if (next === fingerprint.current) return;
    fingerprint.current = next;
    setSnapshot(response.data);
  }, []);

  const refresh = useCallback(async () => {
    if (inFlight.current) {
      queued.current = true;
      return;
    }
    inFlight.current = true;
    try {
      do {
        queued.current = false;
        try {
          await read();
        } catch (cause) {
          if (mounted.current) {
            setError(cause instanceof Error ? cause.message : "Could not read the video queue.");
          }
        }
      } while (queued.current && mounted.current);
    } finally {
      inFlight.current = false;
      if (mounted.current) setLoading(false);
    }
  }, [read]);

  useEffect(() => {
    void refresh();
    const subscribe = window.camxora?.pipeline?.onChange;
    if (!subscribe) return;
    return subscribe(() => {
      void refresh();
    });
  }, [refresh]);

  useEffect(() => {
    const timer = window.setInterval(
      () => void refresh(),
      running ? RUNNING_POLL_MS : IDLE_POLL_MS,
    );
    return () => window.clearInterval(timer);
  }, [refresh, running]);

  const act = useCallback(
    async (run: () => Promise<boolean>) => {
      setBusy(true);
      try {
        return await run();
      } finally {
        if (mounted.current) setBusy(false);
        await refresh();
      }
    },
    [refresh],
  );

  const cancel = useCallback(
    (jobIds?: string[]) =>
      act(async () => {
        const response = await window.camxora.pipeline.cancel(jobIds);
        if (!response.ok) {
          setError(response.error.message);
          return false;
        }
        return response.data.cancelled;
      }),
    [act],
  );

  const retry = useCallback(
    (batchId?: string) =>
      act(async () => {
        const response = await window.camxora.pipeline.retry(batchId);
        if (!response.ok) {
          toast(response.error.message, "danger", 6_000, { key: "progress-action" });
          return false;
        }
        toast(
          response.data.waiting
            ? `${response.data.enqueued} failed renders queued. They start after the current render.`
            : `Rendering ${response.data.enqueued} failed videos again.`,
          "success",
          5_000,
          { key: "progress-action" },
        );
        return response.data.enqueued > 0;
      }),
    [act],
  );

  const merge = useCallback(
    async (batchId: string) => {
      setBusy(true);
      try {
        const response = await window.camxora.pipeline.merge(batchId);
        if (!response.ok) throw new Error(response.error.message);
        setError(null);
        return response.data.output;
      } finally {
        if (mounted.current) setBusy(false);
        await refresh();
      }
    },
    [refresh],
  );

  const start = useCallback(
    () =>
      act(async () => {
        const response = await window.camxora.pipeline.start();
        if (!response.ok) {
          toast(response.error.message, "danger", 6_000, { key: "progress-action" });
          return false;
        }
        toast(
          response.data.started
            ? "Video render continued."
            : "A render is already running. Waiting videos follow by themselves.",
          response.data.started ? "success" : "info",
          5_000,
          { key: "progress-action" },
        );
        return response.data.started;
      }),
    [act],
  );

  const force = useCallback(
    async (request: ForceRequest) => {
      setBusy(true);
      try {
        const response = await window.camxora.pipeline.force(request);
        if (!response.ok) throw new Error(response.error.message);
        setError(null);
        return response.data;
      } finally {
        if (mounted.current) setBusy(false);
        await refresh();
      }
    },
    [refresh],
  );

  const deleteExternal = useCallback(
    async (externalBatchId: string) => {
      const response = await window.camxora.pipeline.deleteExternal(externalBatchId);
      await refresh();
      if (!response.ok) throw new Error(response.error.message);
      return true;
    },
    [refresh],
  );

  const clear = useCallback(
    () =>
      act(async () => {
        const response = await window.camxora.pipeline.clear();
        if (!response.ok) {
          setError(response.error.message);
          return false;
        }
        return response.data.removed > 0;
      }),
    [act],
  );

  const reveal = useCallback(async (filePath: string) => {
    const response = await window.camxora.pipeline.reveal(filePath);
    if (!response.ok) {
      setError(response.error.message);
      return false;
    }
    return true;
  }, []);

  return {
    snapshot,
    loading,
    error,
    busy,
    refresh,
    cancel,
    start,
    retry,
    merge,
    force,
    deleteExternal,
    clear,
    reveal,
  };
}

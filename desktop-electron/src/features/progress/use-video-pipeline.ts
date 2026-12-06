import { useCallback, useEffect, useRef, useState } from "react";
import type {
  PipelineRenderRowRequest,
  PipelineRenderRowResult,
  PipelineSnapshot,
} from "../../../electron/shared/types";

export interface VideoPipelineHandle {
  snapshot: PipelineSnapshot | null;
  loading: boolean;
  error: string | null;
  busy: boolean;
  refresh: () => Promise<void>;
  cancel: () => Promise<boolean>;
  start: () => Promise<boolean>;
  retry: (batchId?: string) => Promise<boolean>;
  /** Render one Progress row on demand (older runs included). */
  renderRow: (request: PipelineRenderRowRequest) => Promise<PipelineRenderRowResult>;
  /** Explicit album merge; resolves with the output path. */
  merge: (batchId: string) => Promise<string>;
  force: (request: {
    mode: "force" | "repair" | "single";
    batchId?: string;
    jobIds?: string[];
  }) => Promise<boolean>;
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
    () =>
      act(async () => {
        const response = await window.camxora.pipeline.cancel();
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
          setError(response.error.message);
          return false;
        }
        return response.data.enqueued > 0;
      }),
    [act],
  );

  const renderRow = useCallback(
    async (request: PipelineRenderRowRequest): Promise<PipelineRenderRowResult> => {
      setBusy(true);
      try {
        const response = await window.camxora.pipeline.renderRow(request);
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

  const merge = useCallback(
    async (batchId: string) => {      setBusy(true);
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
          setError(response.error.message);
          return false;
        }
        return response.data.started;
      }),
    [act],
  );

  const force = useCallback(
    (request: { mode: "force" | "repair" | "single"; batchId?: string; jobIds?: string[] }) =>
      act(async () => {
        const response = await window.camxora.pipeline.force(request);
        if (!response.ok) {
          setError(response.error.message);
          return false;
        }
        return response.data.enqueued > 0;
      }),
    [act],
  );

  const deleteExternal = useCallback(
    (externalBatchId: string) =>
      act(async () => {
        const response = await window.camxora.pipeline.deleteExternal(externalBatchId);
        if (!response.ok) {
          setError(response.error.message);
          return false;
        }
        return response.data.removed >= 0;
      }),
    [act],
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
    renderRow,
    merge,
    force,
    deleteExternal,
    clear,
    reveal,
  };
}

/**
 * Host-side AI Studio client.
 *
 * The desktop main process owns authentication and the SSE connection. The
 * editor only calls view-safe IPC (`vizzy:ai:start`, `vizzy:ai:cancel`) and
 * receives sanitized events over `vizzy:ai-event`.
 */
import { ApiClientError, apiRequest, getAccessToken, getApiBaseUrl } from "../services/api-client";

export type AiStudioMode = "generate" | "modify" | "recreate";

export interface AiStudioTaskRequest {
  mode: AiStudioMode;
  prompt: string;
  options?: Record<string, unknown>;
  composition?: unknown;
  revision?: string;
  registryVersion?: string;
  capabilities?: unknown;
  audio?: unknown;
  performance?: unknown;
  referenceImage?: string;
}

export interface AiStudioStartResult {
  sessionId: string;
  taskId: string;
}

export interface AiStudioCritiqueNode {
  id: string;
  name: string;
  kind?: string;
  paths?: string[];
}

export interface AiStudioCritiqueEffect {
  id: string;
  name: string;
  type?: string;
}

export interface AiStudioCritiqueRepair {
  kind: string;
  target: string;
  property?: string;
  param?: string;
  value?: number | string | boolean;
  reason?: string;
}

export interface AiStudioCritiqueResult {
  score: number;
  verdict: string;
  issues: Array<{ code: string; severity: string; message: string }>;
  repairs: AiStudioCritiqueRepair[];
  provider?: string;
  model?: string;
}

export interface AiStudioEvent {
  event: string;
  data: unknown;
  id?: string;
}

function taskPath(mode: AiStudioMode): string {
  if (mode === "modify") return "/ai/studio/modify";
  if (mode === "recreate") return "/ai/studio/recreate";
  return "/ai/studio/generate";
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export async function startAiStudioTask(
  request: AiStudioTaskRequest,
): Promise<AiStudioStartResult> {
  const { mode, ...body } = request;
  const response = await apiRequest({
    method: "POST",
    path: taskPath(mode),
    body,
    timeoutMs: 180_000,
  });
  const data = objectValue(response.data);
  if (
    !data ||
    typeof data.sessionId !== "string" ||
    typeof data.taskId !== "string"
  ) {
    throw new ApiClientError(
      502,
      "AI_STUDIO_BAD_RESPONSE",
      "The AI Studio did not return a task id.",
      response.data,
    );
  }
  return { sessionId: data.sessionId, taskId: data.taskId };
}

export async function cancelAiStudioTask(taskId: string): Promise<void> {
  await apiRequest({
    method: "POST",
    path: `/ai/studio/tasks/${encodeURIComponent(taskId)}/cancel`,
    body: {},
    timeoutMs: 30_000,
  });
}

/** Ask the backend vision model to review a rendered frame. */
export async function critiqueAiStudioFrame(request: {
  taskId: string;
  prompt: string;
  summary?: string;
  image: string;
  nodes: AiStudioCritiqueNode[];
  effects: AiStudioCritiqueEffect[];
}): Promise<AiStudioCritiqueResult> {
  const response = await apiRequest({
    method: "POST",
    path: "/ai/studio/critique",
    body: request,
    timeoutMs: 120_000,
  });
  const data = objectValue(response.data);
  if (
    !data ||
    typeof data.score !== "number" ||
    typeof data.verdict !== "string" ||
    !Array.isArray(data.repairs)
  ) {
    throw new ApiClientError(
      502,
      "AI_STUDIO_BAD_CRITIQUE",
      "The quality review did not return a report.",
      response.data,
    );
  }
  return data as unknown as AiStudioCritiqueResult;
}

export interface AiStudioAssetBytes {
  bytes: Uint8Array;
  contentType: string;
}

/** Download generated asset bytes with the user's auth session. */
export async function fetchAiStudioAsset(
  assetId: string,
): Promise<AiStudioAssetBytes> {
  const token = getAccessToken();
  if (!token) {
    throw new ApiClientError(401, "UNAUTHORIZED", "Sign in to use AI Studio.");
  }
  const url = `${getApiBaseUrl()}/ai/studio/assets/${encodeURIComponent(assetId)}/content`;
  const response = await fetch(url, {
    method: "GET",
    headers: {
      Accept: "image/*",
      Authorization: `Bearer ${token}`,
      "X-Camxora-Client": "desktop",
    },
  });
  if (!response.ok) {
    const text = await response.text();
    throw new ApiClientError(
      response.status,
      `HTTP_${response.status}`,
      text || `The AI asset download failed (${response.status}).`,
      text,
      undefined,
      response.status === 408 || response.status === 429 || response.status >= 500,
    );
  }
  return {
    bytes: new Uint8Array(await response.arrayBuffer()),
    contentType: response.headers.get("content-type") ?? "",
  };
}

/** Parse one SSE frame; exported for unit tests. */
export function parseSseFrame(block: string): AiStudioEvent | null {
  let event = "message";
  let id: string | undefined;
  const data: string[] = [];
  for (const rawLine of block.split(/\r?\n/)) {
    if (!rawLine || rawLine.startsWith(":")) continue;
    if (rawLine.startsWith("event:")) {
      event = rawLine.slice("event:".length).trim() || "message";
      continue;
    }
    if (rawLine.startsWith("id:")) {
      id = rawLine.slice("id:".length).trim() || undefined;
      continue;
    }
    if (rawLine.startsWith("data:")) {
      data.push(rawLine.slice("data:".length).replace(/^ /, ""));
    }
  }
  if (data.length === 0) return null;
  const raw = data.join("\n");
  let parsed: unknown = raw;
  try {
    parsed = JSON.parse(raw) as unknown;
  } catch {
    // Plain-text SSE data stays a string.
  }
  return { event, data: parsed, id };
}

/**
 * Subscribe to a task's SSE stream. Resolves when the server closes it.
 * `signal` aborts both the fetch and the reader.
 */
export async function subscribeAiStudioEvents(
  taskId: string,
  onEvent: (event: AiStudioEvent) => void | Promise<void>,
  signal: AbortSignal,
): Promise<void> {
  const token = getAccessToken();
  if (!token) {
    throw new ApiClientError(401, "UNAUTHORIZED", "Sign in to use AI Studio.");
  }
  const url = `${getApiBaseUrl()}/ai/studio/tasks/${encodeURIComponent(taskId)}/events`;
  const response = await fetch(url, {
    method: "GET",
    headers: {
      Accept: "text/event-stream",
      Authorization: `Bearer ${token}`,
      "X-Camxora-Client": "desktop",
    },
    signal,
  });
  if (!response.ok) {
    const text = await response.text();
    throw new ApiClientError(
      response.status,
      `HTTP_${response.status}`,
      text || `The AI event stream failed (${response.status}).`,
      text,
      undefined,
      response.status === 408 || response.status === 429 || response.status >= 500,
    );
  }
  if (!response.body) {
    throw new ApiClientError(502, "AI_STREAM_EMPTY", "The AI event stream was empty.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      while (true) {
        const match = /\r?\n\r?\n/.exec(buffer);
        if (!match) break;
        const block = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        const event = parseSseFrame(block);
        if (event) await onEvent(event);
      }
    }
    buffer += decoder.decode();
    const tail = parseSseFrame(buffer);
    if (tail) await onEvent(tail);
  } finally {
    reader.releaseLock();
  }
}

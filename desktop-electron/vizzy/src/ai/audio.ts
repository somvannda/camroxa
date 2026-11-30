/**
 * Live audio state for AI planning.
 *
 * The editor exposes a small read-only reader from the patched `main.ts`; the
 * AI layer never touches the AudioBuffer directly.
 */
export interface AiAudioStatus {
  loaded: boolean;
  name: string;
  duration: number;
  impactMax: number;
}

export const NO_AUDIO: AiAudioStatus = {
  loaded: false,
  name: "",
  duration: 0,
  impactMax: 0,
};

function numberValue(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function readAudioStatus(): AiAudioStatus {
  const reader = (
    globalThis as { __camxoraAiAudioStatus?: () => unknown }
  ).__camxoraAiAudioStatus;
  if (typeof reader !== "function") return NO_AUDIO;
  try {
    const raw = reader();
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return NO_AUDIO;
    const record = raw as Record<string, unknown>;
    return {
      loaded: record.loaded === true,
      name: typeof record.name === "string" ? record.name : "",
      duration: numberValue(record.duration),
      impactMax: numberValue(record.impactMax),
    };
  } catch {
    return NO_AUDIO;
  }
}

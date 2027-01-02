/** A merged video above this size is slow to upload and easy to avoid. */
export const LARGE_MERGE_BYTES = 10 * 1024 ** 3;

/** Bytes a render of this length takes at a fixed bitrate. */
export function estimateVideoBytes(
  videoMbps: number,
  audioKbps: number,
  seconds: number,
): number {
  return Math.round(((videoMbps * 1_000_000 + audioKbps * 1_000) / 8) * Math.max(0, seconds));
}

/** Same unit File Explorer shows. */
export function formatGigabytes(bytes: number): string {
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

export interface LargeMergeAlert {
  batchId: string;
  album: string;
  branch: "long" | "reel";
  bytes: number;
  /** False before rendering (an estimate), true once the file exists. */
  final: boolean;
}

export function largeMergeMessage(alert: LargeMergeAlert): string {
  const name = alert.album || "This run";
  return alert.final
    ? `${name}: the merged video is ${formatGigabytes(alert.bytes)}. Uploading it will take long. Lower the bitrate or resolution in the template's Export settings for the next run.`
    : `${name}: the merged video will be about ${formatGigabytes(alert.bytes)}. To make it smaller, cancel the render, lower the bitrate or resolution in the template's Export settings, then force regenerate.`;
}

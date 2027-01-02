/**
 * Default video bitrate in Mbps, shared by the Export rail, the save-template
 * dialog, single renders and the batch pipeline.
 *
 * It follows the short side, so a 1080x1920 reel counts as 1080p instead of 4K.
 * The values sit at or a little above YouTube's upload guideline for standard
 * frame rates (1080p 8, 1440p 16, 2160p 35-45 Mbps). Before 2.8.1 a 4K mix used
 * 75 Mbps, which made a 75-minute video about 42 GB.
 */
export function defaultExportBitrate(width: number, height: number): number {
  const side = Math.min(width, height);
  if (side <= 480) return 5;
  if (side <= 720) return 8;
  if (side <= 1080) return 12;
  if (side <= 1440) return 20;
  if (side <= 2160) return 40;
  return 80;
}

/** Defaults that earlier versions wrote into templates, by height. */
export function isLegacyDefaultBitrate(height: number, bitrate: number): boolean {
  if (height <= 480) return false;
  if (height <= 720) return bitrate === 15;
  if (height <= 1080) return bitrate === 25;
  if (height <= 1440) return bitrate === 50;
  return bitrate === 75;
}

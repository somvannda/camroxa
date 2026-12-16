/**
 * Pure audio highlight-window selection for 9:16 reels.
 *
 * No Electron / filesystem imports: tests and the render orchestrator feed a
 * decoded mono PCM buffer, and this module chooses the most interesting
 * contiguous window of `durationSec` seconds using loudness, spectral flux,
 * band energy and repeated high-energy (chorus/drop) sections.
 */

export interface HighlightOptions {
  /** Requested clip length in seconds. 0 means "full song" (start at 0). */
  durationSec: number;
}

export interface HighlightResult {
  startSec: number;
  /** Actual clip duration (requested length, or song length when shorter). */
  durationSec: number;
  score: number;
  confidence: number;
  reason: string;
}

const BIN_SEC = 0.5;
const FFT_SIZE = 512;
const FFT_BINS = FFT_SIZE / 2 + 1;
const ANALYSIS_SAMPLE_RATE = 16_000;

function clamp01(value: number): number {
  return Math.max(0, Math.min(1, value));
}

function percentileNormalize(values: Float64Array): Float64Array {
  const out = new Float64Array(values.length);
  if (values.length === 0) return out;
  let min = Infinity;
  const sorted = Array.from(values).sort((a, b) => a - b);
  min = sorted[0] ?? 0;
  const p95 = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.95))] ?? min;
  const span = p95 - min;
  if (!Number.isFinite(span) || span <= 1e-12) return out;
  for (let index = 0; index < values.length; index += 1) {
    out[index] = clamp01((values[index] - min) / span);
  }
  return out;
}

function movingAverage(values: Float64Array, radius: number): Float64Array {
  const out = new Float64Array(values.length);
  for (let index = 0; index < values.length; index += 1) {
    let sum = 0;
    let count = 0;
    for (let k = Math.max(0, index - radius); k <= Math.min(values.length - 1, index + radius); k += 1) {
      sum += values[k];
      count += 1;
    }
    out[index] = count > 0 ? sum / count : 0;
  }
  return out;
}

function smoothstep(value: number, edge0: number, edge1: number): number {
  if (edge1 <= edge0) return value >= edge1 ? 1 : 0;
  const t = clamp01((value - edge0) / (edge1 - edge0));
  return t * t * (3 - 2 * t);
}

/** In-place iterative radix-2 FFT. `re.length` must be a power of two. */
function fft(re: Float64Array, im: Float64Array): void {
  const n = re.length;
  for (let i = 1, j = 0; i < n; i += 1) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) {
      const tr = re[i];
      re[i] = re[j];
      re[j] = tr;
      const ti = im[i];
      im[i] = im[j];
      im[j] = ti;
    }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const angle = (-2 * Math.PI) / len;
    const wLenCos = Math.cos(angle);
    const wLenSin = Math.sin(angle);
    const half = len >> 1;
    for (let i = 0; i < n; i += len) {
      let wRe = 1;
      let wIm = 0;
      for (let j = 0; j < half; j += 1) {
        const uRe = re[i + j];
        const uIm = im[i + j];
        const vRe = re[i + j + half] * wRe - im[i + j + half] * wIm;
        const vIm = re[i + j + half] * wIm + im[i + j + half] * wRe;
        re[i + j] = uRe + vRe;
        im[i + j] = uIm + vIm;
        re[i + j + half] = uRe - vRe;
        im[i + j + half] = uIm - vIm;
        const nextWRe = wRe * wLenCos - wIm * wLenSin;
        wIm = wRe * wLenSin + wIm * wLenCos;
        wRe = nextWRe;
      }
    }
  }
}

interface BinFeatures {
  rms: Float64Array;
  flux: Float64Array;
  low: Float64Array;
  mid: Float64Array;
  high: Float64Array;
  brightness: Float64Array;
}

function extractBinFeatures(
  samples: Int16Array | Float32Array,
  sampleRate: number,
): { binCount: number; features: BinFeatures } {
  const scale = samples instanceof Int16Array ? 1 / 32768 : 1;
  const totalSamples = samples.length;
  const totalDuration = totalSamples / sampleRate;
  const binCount = Math.max(1, Math.ceil(totalDuration / BIN_SEC));
  const rmsSum = new Float64Array(binCount);
  const fluxSum = new Float64Array(binCount);
  const lowSum = new Float64Array(binCount);
  const midSum = new Float64Array(binCount);
  const highSum = new Float64Array(binCount);
  const brightSum = new Float64Array(binCount);
  const counts = new Float64Array(binCount);

  const window = new Float64Array(FFT_SIZE);
  for (let i = 0; i < FFT_SIZE; i += 1) {
    window[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (FFT_SIZE - 1));
  }
  const re = new Float64Array(FFT_SIZE);
  const im = new Float64Array(FFT_SIZE);
  const prevMagnitude = new Float64Array(FFT_BINS);
  const binHz = sampleRate / FFT_SIZE;
  const lowMaxBin = Math.min(FFT_BINS - 1, Math.max(1, Math.floor(200 / binHz)));
  const midMinBin = Math.min(FFT_BINS - 1, Math.max(lowMaxBin + 1, Math.floor(200 / binHz)));
  const midMaxBin = Math.min(FFT_BINS - 1, Math.max(midMinBin, Math.floor(3000 / binHz)));
  const highMinBin = Math.min(FFT_BINS - 1, Math.max(midMaxBin + 1, Math.floor(3000 / binHz)));

  for (let start = 0; start + FFT_SIZE <= totalSamples; start += FFT_SIZE) {
    let energy = 0;
    for (let i = 0; i < FFT_SIZE; i += 1) {
      const value = samples[start + i] * scale;
      energy += value * value;
      re[i] = value * window[i];
      im[i] = 0;
    }
    fft(re, im);

    let flux = 0;
    let low = 0;
    let mid = 0;
    let high = 0;
    let centroidNum = 0;
    let centroidDen = 0;
    for (let bin = 0; bin < FFT_BINS; bin += 1) {
      const magnitude = Math.hypot(re[bin], im[bin]);
      if (bin > 0) {
        const delta = magnitude - prevMagnitude[bin];
        if (delta > 0) flux += delta;
      }
      prevMagnitude[bin] = magnitude;
      const power = magnitude * magnitude;
      if (bin <= lowMaxBin) low += power;
      else if (bin >= midMinBin && bin <= midMaxBin) mid += power;
      else if (bin >= highMinBin) high += power;
      centroidNum += magnitude * bin * binHz;
      centroidDen += magnitude;
    }
    const brightness =
      centroidDen > 1e-9
        ? (centroidNum / centroidDen) / (sampleRate / 2)
        : high / (low + mid + high + 1e-9);

    const timeSec = start / sampleRate;
    const binIndex = Math.min(binCount - 1, Math.floor(timeSec / BIN_SEC));
    rmsSum[binIndex] += Math.sqrt(energy / FFT_SIZE);
    fluxSum[binIndex] += flux;
    lowSum[binIndex] += low;
    midSum[binIndex] += mid;
    highSum[binIndex] += high;
    brightSum[binIndex] += brightness;
    counts[binIndex] += 1;
  }

  for (let index = 0; index < binCount; index += 1) {
    const count = counts[index] || 1;
    rmsSum[index] /= count;
    fluxSum[index] /= count;
    lowSum[index] /= count;
    midSum[index] /= count;
    highSum[index] /= count;
    brightSum[index] /= count;
  }

  return {
    binCount,
    features: {
      rms: rmsSum,
      flux: fluxSum,
      low: lowSum,
      mid: midSum,
      high: highSum,
      brightness: brightSum,
    },
  };
}

/**
 * Pick the most interesting contiguous window from decoded mono PCM.
 *
 * `samples` may be Int16 PCM (as returned by `decodeAudioMonoPcm`) or normalized
 * Float32 samples (-1..1). `durationSec <= 0` or a song shorter than the request
 * returns the whole song from 0.
 */
export function selectHighlightWindow(
  samples: Int16Array | Float32Array,
  sampleRate: number,
  options: HighlightOptions,
): HighlightResult {
  const totalDuration = samples.length / Math.max(1, sampleRate);
  const requested = Number(options.durationSec) || 0;
  if (totalDuration <= 0) {
    return { startSec: 0, durationSec: 0, score: 0, confidence: 0, reason: "empty audio" };
  }
  if (requested <= 0 || requested >= totalDuration - 0.05) {
    return {
      startSec: 0,
      durationSec: Math.min(requested > 0 ? Math.max(totalDuration, requested) : totalDuration, totalDuration),
      score: 1,
      confidence: 1,
      reason: "full song",
    };
  }

  const targetDuration = Math.min(requested, totalDuration);
  const { binCount, features } = extractBinFeatures(samples, sampleRate);
  if (binCount === 0) {
    return { startSec: 0, durationSec: targetDuration, score: 0, confidence: 0, reason: "fallback" };
  }

  const rmsN = percentileNormalize(features.rms);
  const fluxN = percentileNormalize(features.flux);
  const lowN = percentileNormalize(features.low);
  const midN = percentileNormalize(features.mid);
  const highN = percentileNormalize(features.high);
  const brightnessN = percentileNormalize(features.brightness);

  const rawInterest = new Float64Array(binCount);
  for (let index = 0; index < binCount; index += 1) {
    rawInterest[index] =
      0.32 * rmsN[index] +
      0.22 * fluxN[index] +
      0.16 * midN[index] +
      0.14 * lowN[index] +
      0.16 * brightnessN[index];
  }
  const interest = movingAverage(rawInterest, 1);

  // Repeated high-energy sections: two choruses/drops resemble each other after
  // mean-centering, while a one-off loud bridge has no distant match.
  const dims = [rmsN, lowN, midN, highN];
  const means = dims.map((values) => {
    let sum = 0;
    for (let index = 0; index < values.length; index += 1) sum += values[index];
    return sum / Math.max(1, values.length);
  });
  const vectors: Float64Array[] = [];
  for (let index = 0; index < binCount; index += 1) {
    const vector = new Float64Array(dims.length);
    let norm = 0;
    for (let d = 0; d < dims.length; d += 1) {
      const v = dims[d][index] - means[d];
      vector[d] = v;
      norm += v * v;
    }
    const length = Math.sqrt(norm);
    if (length > 1e-9) {
      for (let d = 0; d < vector.length; d += 1) vector[d] /= length;
    }
    vectors.push(vector);
  }
  const minSeparation = Math.max(2, Math.min(5, Math.floor(binCount / 6)));
  const repeatBonus = new Float64Array(binCount);
  for (let i = 0; i < binCount; i += 1) {
    let matches = 0;
    for (let j = 0; j < binCount; j += 1) {
      if (Math.abs(i - j) < minSeparation) continue;
      let dot = 0;
      for (let d = 0; d < dims.length; d += 1) dot += vectors[i][d] * vectors[j][d];
      if (dot >= 0.93) matches += 1;
    }
    const repeat = clamp01(matches / 8);
    repeatBonus[i] = repeat * smoothstep(rmsN[i] + midN[i] * 0.5, 0.45, 0.8);
  }
  const repeatSmoothed = movingAverage(repeatBonus, 1);

  const windowBins = Math.max(1, Math.min(binCount, Math.round(targetDuration / BIN_SEC)));
  const maxStart = Math.max(0, binCount - windowBins);
  let bestStart = 0;
  let bestScore = -Infinity;
  const scores: number[] = [];
  for (let start = 0; start <= maxStart; start += 1) {
    let sum = 0;
    let quiet = 0;
    for (let k = start; k < start + windowBins; k += 1) {
      sum += interest[k] + 0.35 * repeatSmoothed[k];
      if (rmsN[k] < 0.12) quiet += 1;
    }
    const score = sum / windowBins - 0.25 * (quiet / windowBins);
    scores.push(score);
    if (score > bestScore + 1e-9) {
      bestScore = score;
      bestStart = start;
    }
  }
  if (!Number.isFinite(bestScore)) bestScore = 0;

  // Snap to a nearby strong onset so the clip does not start mid-hit.
  let snappedStart = bestStart;
  let bestFlux = -1;
  for (let candidate = Math.max(0, bestStart - 2); candidate <= Math.min(maxStart, bestStart + 2); candidate += 1) {
    const flux = fluxN[candidate] + 0.5 * fluxN[Math.max(0, candidate - 1)];
    if (flux > bestFlux + 1e-9) {
      bestFlux = flux;
      snappedStart = candidate;
    }
  }

  const maxStartSec = Math.max(0, totalDuration - targetDuration);
  const startSec = Math.max(0, Math.min(maxStartSec, snappedStart * BIN_SEC));
  let windowRepeat = 0;
  for (let k = snappedStart; k < Math.min(binCount, snappedStart + windowBins); k += 1) {
    windowRepeat += repeatSmoothed[k];
  }
  windowRepeat /= Math.max(1, windowBins);
  const median = [...scores].sort((a, b) => a - b)[Math.floor(scores.length / 2)] ?? 0;
  const confidence = clamp01(0.5 + (bestScore - median) * 2);
  const reason =
    windowRepeat >= 0.12
      ? "repeated high-energy chorus/drop"
      : "high-energy section";
  return {
    startSec,
    durationSec: targetDuration,
    score: bestScore,
    confidence,
    reason,
  };
}

export const HIGHLIGHT_SAMPLE_RATE = ANALYSIS_SAMPLE_RATE;

/**
 * Conversion between the reference's `scaleMultiplier` and the editor's percent
 * controller. The path renderer draws the reference item 1:1, so the controller
 * stores the reference factor x100 (1.75x = 175%). The old shader-calibrated
 * conversion is kept only to migrate studio-project v1 saves.
 */
// The path renderer draws the reference item 1:1, so the controller stores
// the reference factor x100 (1.75x = 175%). The shader-era calibration is
// kept only to migrate studio-project v1 saves.
export const REFERENCE_SCALE_AT_SNAPSHOT = 1;
export const OUR_SCALE_AT_SNAPSHOT = 100;
const LEGACY_OUR_SCALE_AT_SNAPSHOT = 103;
const LEGACY_REFERENCE_SCALE_AT_SNAPSHOT = 2.225;

export function scaleMultiplierFromReference(value: number): number {
  return value * OUR_SCALE_AT_SNAPSHOT;
}

export function scaleMultiplierToReference(value: number): number {
  return value / OUR_SCALE_AT_SNAPSHOT;
}

/** Convert an old shader-calibrated controller value to the current percent. */
export function migrateLegacyScaleMultiplier(value: number): number {
  const legacyUnitsPerReference =
    LEGACY_OUR_SCALE_AT_SNAPSHOT / LEGACY_REFERENCE_SCALE_AT_SNAPSHOT;
  return (value / legacyUnitsPerReference) * OUR_SCALE_AT_SNAPSHOT;
}

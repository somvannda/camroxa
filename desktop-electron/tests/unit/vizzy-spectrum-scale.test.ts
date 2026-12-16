import { describe, expect, it } from "vitest";
import {
  migrateLegacyScaleMultiplier,
  scaleMultiplierFromReference,
  scaleMultiplierToReference,
} from "../../vizzy/src/domain/reference-scale";

describe("vizzy spectrum scale units", () => {
  it("maps reference factors to controller percent at 100 per factor", () => {
    expect(scaleMultiplierFromReference(1.75)).toBe(175);
    expect(scaleMultiplierFromReference(3.25)).toBe(325);
    expect(scaleMultiplierToReference(222.5)).toBeCloseTo(2.225, 5);
    expect(scaleMultiplierToReference(30)).toBeCloseTo(0.3, 5);
  });

  it("migrates old shader-calibrated controller values", () => {
    const legacyMin = scaleMultiplierFromLegacyReference(1.75);
    const legacyMax = scaleMultiplierFromLegacyReference(3.25);
    expect(migrateLegacyScaleMultiplier(legacyMin)).toBeCloseTo(175, 5);
    expect(migrateLegacyScaleMultiplier(legacyMax)).toBeCloseTo(325, 5);
  });
});

function scaleMultiplierFromLegacyReference(value: number): number {
  return (value * 103) / 2.225;
}

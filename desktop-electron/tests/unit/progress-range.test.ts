import { describe, expect, it } from "vitest";
import { rangeError, setRangeEndpoint } from "../../src/features/progress/progress-format";

describe("progress date range", () => {
  it("lets From move into the future by dragging To along", () => {
    const range = setRangeEndpoint({ from: "2026-11-29", to: "2026-11-29" }, "from", "2026-12-05");
    expect(range).toEqual({ from: "2026-12-05", to: "2026-12-05" });
    expect(rangeError(range.from, range.to)).toBeNull();
  });

  it("keeps To when From stays inside the range", () => {
    const range = setRangeEndpoint({ from: "2026-11-01", to: "2026-11-29" }, "from", "2026-11-10");
    expect(range).toEqual({ from: "2026-11-10", to: "2026-11-29" });
  });

  it("pulls From back when To moves before it", () => {
    const range = setRangeEndpoint({ from: "2026-11-10", to: "2026-11-29" }, "to", "2026-11-05");
    expect(range).toEqual({ from: "2026-11-05", to: "2026-11-05" });
  });

  it("accepts an empty value without inventing a range", () => {
    expect(setRangeEndpoint({ from: "2026-11-10", to: "2026-11-29" }, "from", "")).toEqual({
      from: "",
      to: "2026-11-29",
    });
  });
});

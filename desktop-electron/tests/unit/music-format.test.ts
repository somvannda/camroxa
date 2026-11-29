import { describe, expect, it } from "vitest";
import {
  manualChannelFolder,
  planManualRunDirectories,
  uniqueRunLabel,
} from "../../src/features/music/music-format";

describe("manual run folders", () => {
  it("builds the channel folder under the chosen base", () => {
    expect(manualChannelFolder("D:\\Suno\\", "bass-nova")).toBe("D:\\Suno\\bass-nova");
    expect(manualChannelFolder("", "bass-nova")).toBe("");
  });

  it("uses the first free label", () => {
    expect(uniqueRunLabel("2026-11-29", [])).toBe("2026-11-29");
    expect(uniqueRunLabel("2026-11-29", ["2026-11-28"])).toBe("2026-11-29");
  });

  it("adds the next suffix when the folder exists", () => {
    expect(uniqueRunLabel("2026-11-29", ["2026-11-29"])).toBe("2026-11-29_02");
    expect(uniqueRunLabel("2026-11-29", ["2026-11-29", "2026-11-29_02"])).toBe(
      "2026-11-29_03",
    );
  });

  it("compares case-insensitively, like Windows", () => {
    expect(uniqueRunLabel("2026-11-29", ["2026-11-29_02", "2026-11-29"])).toBe(
      "2026-11-29_03",
    );
  });

  it("keeps both channels on the same folder name", () => {
    const planned = planManualRunDirectories({
      baseDir: "D:\\Suno",
      okProfileFolder: "bass-nova",
      altProfileFolder: "beattok-remixes",
      runLabel: "2026-11-29_02",
    });
    expect(planned.okRunDir).toBe("D:\\Suno\\bass-nova\\2026-11-29_02");
    expect(planned.altRunDir).toBe("D:\\Suno\\beattok-remixes\\2026-11-29_02");
    expect(planned.runFolderName).toBe("2026-11-29_02");
  });
});

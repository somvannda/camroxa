import { afterEach, describe, expect, it } from "vitest";
import { NO_AUDIO, readAudioStatus } from "../../vizzy/src/ai/audio";

type AudioReaderGlobal = {
  __camxoraAiAudioStatus?: () => unknown;
};

afterEach(() => {
  delete (globalThis as AudioReaderGlobal).__camxoraAiAudioStatus;
});

describe("AI audio status", () => {
  it("reports no audio when the editor does not expose a reader", () => {
    expect(readAudioStatus()).toEqual(NO_AUDIO);
  });

  it("reads the loaded track and impact normaliser", () => {
    (globalThis as AudioReaderGlobal).__camxoraAiAudioStatus = () => ({
      loaded: true,
      name: "track.mp3",
      duration: 182.5,
      impactMax: 1240.25,
    });
    expect(readAudioStatus()).toEqual({
      loaded: true,
      name: "track.mp3",
      duration: 182.5,
      impactMax: 1240.25,
    });
  });

  it("treats malformed or throwing readers as no audio", () => {
    (globalThis as AudioReaderGlobal).__camxoraAiAudioStatus = () => "nope";
    expect(readAudioStatus()).toEqual(NO_AUDIO);

    (globalThis as AudioReaderGlobal).__camxoraAiAudioStatus = () => {
      throw new Error("boom");
    };
    expect(readAudioStatus()).toEqual(NO_AUDIO);

    (globalThis as AudioReaderGlobal).__camxoraAiAudioStatus = () => ({
      loaded: "yes",
      duration: Number.NaN,
    });
    expect(readAudioStatus()).toEqual({
      loaded: false,
      name: "",
      duration: 0,
      impactMax: 0,
    });
  });
});

import { describe, expect, it } from "vitest";
import { parseSseFrame } from "../../electron/vizzy-host/ai-studio-client";

describe("AI Studio SSE parser", () => {
  it("parses a JSON event frame", () => {
    expect(
      parseSseFrame('event: stage.started\nid: 7\ndata: {"stageId":"layers","title":"Creating layers"}'),
    ).toEqual({
      event: "stage.started",
      id: "7",
      data: { stageId: "layers", title: "Creating layers" },
    });
  });

  it("joins multi-line data and keeps plain text", () => {
    expect(parseSseFrame("event: task.completed\ndata: done\ndata: now")).toEqual({
      event: "task.completed",
      data: "done\nnow",
    });
  });

  it("ignores comments, heartbeats and empty frames", () => {
    expect(parseSseFrame(": ping")).toBeNull();
    expect(parseSseFrame("event: no-data")).toBeNull();
  });

  it("defaults to the message event and strips one data space", () => {
    expect(parseSseFrame("data:  hello")).toEqual({
      event: "message",
      data: " hello",
    });
  });
});

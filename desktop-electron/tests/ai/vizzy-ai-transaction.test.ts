import { describe, expect, it } from "vitest";
import { History } from "../../vizzy/src/domain/undo";
import {
  HistoryTransaction,
  withHistoryTransaction,
} from "../../vizzy/src/ai/transaction";

function entry(name: string, calls: string[]) {
  return {
    label: name,
    undo: () => calls.push(`undo:${name}`),
    redo: () => calls.push(`redo:${name}`),
  };
}

describe("AI history transactions", () => {
  it("commits captured entries as one undo group", () => {
    const history = new History();
    const calls: string[] = [];
    const transaction = new HistoryTransaction(history, "AI build");
    history.push(entry("a", calls));
    history.push(entry("b", calls));
    expect(transaction.entryCount).toBe(2);
    expect(history.labels()).toEqual([]);

    transaction.commit();
    expect(history.labels()).toEqual(["AI build"]);
    history.undo();
    expect(calls).toEqual(["undo:b", "undo:a"]);
    calls.length = 0;
    history.redo();
    expect(calls).toEqual(["redo:a", "redo:b"]);
  });

  it("rolls back captured entries without touching history", () => {
    const history = new History();
    const calls: string[] = [];
    const transaction = new HistoryTransaction(history, "AI failed");
    history.push(entry("a", calls));
    history.push(entry("b", calls));
    transaction.rollback();
    expect(calls).toEqual(["undo:b", "undo:a"]);
    expect(history.labels()).toEqual([]);
    expect(history.canUndo()).toBe(false);
  });

  it("rolls back when the transaction function throws", () => {
    const history = new History();
    const calls: string[] = [];
    expect(() =>
      withHistoryTransaction(history, "AI throw", () => {
        history.push(entry("a", calls));
        throw new Error("boom");
      }),
    ).toThrow("boom");
    expect(calls).toEqual(["undo:a"]);
    expect(history.labels()).toEqual([]);
  });
});

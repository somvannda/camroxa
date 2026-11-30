/**
 * Grouped undo transactions for AI command batches.
 *
 * Existing editor mutations already push their own inverse entry through
 * `History.push`. A transaction temporarily collects those entries and commits
 * one labelled group. Undo runs the collected entries in reverse; redo runs
 * them forward. A failed stage calls `rollback()` and leaves both the project
 * and the history stack unchanged.
 *
 * The implementation lives in `src/ai` so `src/domain/undo.ts` stays untouched
 * and parity-clean. It does not change the four undo operation shapes; it only
 * composes their existing inverse entries.
 */
import type { History, HistoryEntry } from "../domain/undo";

const ACTIVE_GROUPS = new WeakMap<History, HistoryTransaction>();

export type TransactionState = "open" | "committed" | "rolled-back";

export class HistoryTransaction {
  private readonly originalPush: (entry: HistoryEntry) => void;
  private readonly entries: HistoryEntry[] = [];
  private state: TransactionState = "open";

  constructor(
    private readonly history: History,
    readonly label: string,
  ) {
    if (ACTIVE_GROUPS.has(history)) {
      throw new Error("A history transaction is already open for this editor.");
    }
    ACTIVE_GROUPS.set(history, this);
    this.originalPush = history.push.bind(history);
    history.push = (entry: HistoryEntry) => {
      this.entries.push(entry);
    };
  }

  get status(): TransactionState {
    return this.state;
  }

  /** Number of underlying mutation entries captured so far. */
  get entryCount(): number {
    return this.entries.length;
  }

  /** Capture one extra entry directly, e.g. an operation that bypasses helpers. */
  push(entry: HistoryEntry): void {
    this.assertOpen();
    this.entries.push(entry);
  }

  /**
   * Commit the group as one undo entry. No-op when nothing was pushed.
   * Returns the committed entry, or null for an empty group.
   */
  commit(): HistoryEntry | null {
    this.assertOpen();
    this.state = "committed";
    this.restorePush();
    if (this.entries.length === 0) return null;

    const entries = [...this.entries];
    const group: HistoryEntry = {
      label: this.label,
      undo: () => {
        for (let index = entries.length - 1; index >= 0; index -= 1) {
          entries[index].undo();
        }
      },
      redo: () => {
        for (const entry of entries) entry.redo();
      },
    };
    this.originalPush(group);
    return group;
  }

  /**
   * Undo everything captured and leave the previous history stack untouched.
   * Safe to call twice; the second call is a no-op.
   */
  rollback(): void {
    if (this.state !== "open") return;
    this.state = "rolled-back";
    this.restorePush();
    for (let index = this.entries.length - 1; index >= 0; index -= 1) {
      try {
        this.entries[index].undo();
      } catch {
        // Rollback is best-effort; the first failure must not trap later undos.
      }
    }
    this.entries.length = 0;
  }

  private restorePush(): void {
    ACTIVE_GROUPS.delete(this.history);
    this.history.push = this.originalPush;
  }

  private assertOpen(): void {
    if (this.state !== "open") {
      throw new Error(
        `History transaction "${this.label}" is already ${this.state}.`,
      );
    }
  }
}

/**
 * Run a synchronous mutation inside a group and commit it.
 *
 * Commands must not await inside `fn`: the history push override is process-wide
 * for that editor instance, and an interleaved UI edit would be captured into
 * the wrong group.
 */
export function withHistoryTransaction<T>(
  history: History,
  label: string,
  fn: (transaction: HistoryTransaction) => T,
): T {
  const transaction = new HistoryTransaction(history, label);
  try {
    const result = fn(transaction);
    transaction.commit();
    return result;
  } catch (error) {
    transaction.rollback();
    throw error;
  }
}

/**
 * Live application of streamed AI build stages.
 *
 * The backend streams one `stage.commands` event per stage. Each batch runs
 * through the validated command API and joins a single history transaction that
 * is opened on the first stage and committed on completion. A cancelled or
 * failed build rolls the whole group back, so the preview never leaves a
 * half-applied composition behind.
 */
import {
  executeCommandBatch,
  getCommandHost,
  type CommandHost,
} from "./commands";
import type {
  ClientId,
  CommandBatch,
  CommandResult,
  EditorMutationCommand,
} from "./command-types";
import { HistoryTransaction } from "./transaction";
import type { RefKind } from "./validate";

export interface StageCommandPayload {
  stageId: string;
  commands: EditorMutationCommand[];
}

export interface StageApplyResult {
  ok: boolean;
  stageId: string;
  applied: string[];
  message?: string;
}

export interface BuildSessionOptions {
  host?: CommandHost;
  label?: string;
  registryVersion?: string;
}

let buildCounter = 0;

function newBuildId(): string {
  buildCounter += 1;
  const random = globalThis.crypto?.randomUUID?.();
  return random ? `ai-build-${random}` : `ai-build-${Date.now()}-${buildCounter}`;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** Accept only command-shaped entries; the editor still validates every field. */
export function readStageCommands(
  stageId: unknown,
  commands: unknown,
): StageCommandPayload | null {
  if (typeof stageId !== "string" || !stageId) return null;
  if (!Array.isArray(commands)) return null;
  const valid: EditorMutationCommand[] = [];
  for (const entry of commands) {
    const command = asRecord(entry);
    if (!command || typeof command.op !== "string" || !command.op) continue;
    valid.push(command as unknown as EditorMutationCommand);
  }
  return { stageId, commands: valid };
}

export class AiBuildSession {
  readonly buildId = newBuildId();
  private readonly host: CommandHost;
  private readonly label: string;
  private readonly registryVersion: string;
  private transaction: HistoryTransaction | null = null;
  private readonly refs: Record<ClientId, string> = {};
  private readonly refKinds = new Map<string, RefKind>();
  private closed = false;
  private stageCount = 0;

  constructor(options: BuildSessionOptions = {}) {
    this.host = options.host ?? getCommandHost();
    this.label = options.label ?? "AI build";
    this.registryVersion =
      options.registryVersion ?? this.host.registryVersion?.() ?? "ai-studio";
  }

  get active(): boolean {
    return !this.closed;
  }

  get appliedStages(): number {
    return this.stageCount;
  }

  /** Resolved refs created across the whole build. */
  get resolvedRefs(): Record<ClientId, string> {
    return { ...this.refs };
  }

  private ensureTransaction(): HistoryTransaction {
    if (!this.transaction) {
      this.transaction = new HistoryTransaction(this.host.history, this.label);
    }
    return this.transaction;
  }

  private batchFor(stageId: string, commands: EditorMutationCommand[]): CommandBatch {
    return {
      v: 1,
      groupId: this.buildId,
      transactionId: `${this.buildId}:${stageId}`,
      label: `${this.label} · ${stageId}`,
      stage: stageId,
      registryVersion: this.registryVersion,
      commands,
    };
  }

  /** Apply one streamed stage; aborts the build when the batch fails. */
  applyStage(stageId: string, commands: EditorMutationCommand[]): StageApplyResult {
    if (this.closed) {
      return {
        ok: false,
        stageId,
        applied: [],
        message: "The AI build is no longer active.",
      };
    }
    if (commands.length === 0) {
      return { ok: true, stageId, applied: [] };
    }

    const transaction = this.ensureTransaction();
    let result: CommandResult;
    try {
      result = executeCommandBatch(this.batchFor(stageId, commands), this.host, {
        transaction,
        refs: this.refs,
        validateRefs: this.refKinds,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.abort();
      return { ok: false, stageId, applied: [], message };
    }

    if (!result.ok) {
      const message =
        result.error?.message ?? "The AI stage could not be applied.";
      this.abort();
      return { ok: false, stageId, applied: [], message };
    }

    this.stageCount += 1;
    return { ok: true, stageId, applied: result.applied };
  }

  /** Commit every applied stage as one undo entry. */
  complete(): { canUndo: boolean; stages: number } {
    if (this.closed) return { canUndo: false, stages: this.stageCount };
    this.closed = true;
    const transaction = this.transaction;
    if (!transaction || transaction.entryCount === 0) {
      if (transaction) transaction.commit();
      return { canUndo: false, stages: this.stageCount };
    }
    const entry = transaction.commit();
    return { canUndo: entry !== null, stages: this.stageCount };
  }

  /** Undo every applied stage and drop the group from history. */
  abort(): void {
    if (this.closed) return;
    this.closed = true;
    this.transaction?.rollback();
    this.transaction = null;
  }
}

/**
 * Editor-side AI bridge.
 *
 * The host sends `ai-command` requests over the existing `vizzy:bridge`
 * channel. This module executes them against the live editor and replies with
 * `aiReply`. It is loaded after the host adapter so `installCommandHost` has
 * already run.
 *
 * No backend secrets or host paths enter this layer. The host owns transport,
 * authentication, task state and asset downloads; the editor owns the command
 * API and validation.
 */
import "./layout";
import { serializeProject } from "../domain/project-snapshot";
import type {
  VizzyAiCommand,
  VizzyAiReply,
  VizzyHostBridge,
} from "../host/bridge";
import { readAudioStatus } from "./audio";
import { buildCapabilityRegistry } from "./capabilities";
import { buildCapabilityDigest } from "./digest";
import { probeRender } from "./probe";
import { executeCommandBatch, getCommandHost } from "./commands";
import type { CommandBatch } from "./command-types";
import { validateComposition } from "./validate";

const bridge = (
  window as unknown as { camxoraVizzy?: VizzyHostBridge }
).camxoraVizzy;

function editorVersion(): string {
  const value = (globalThis as { __CAMXORA_EDITOR_VERSION__?: unknown })
    .__CAMXORA_EDITOR_VERSION__;
  return typeof value === "string" && value.length > 0 ? value : "unknown";
}

function reply(payload: VizzyAiReply): void {
  bridge?.aiReply(payload);
}

function fail(requestId: string, code: string, error: unknown): void {
  reply({
    requestId,
    ok: false,
    error: {
      code,
      message:
        error instanceof Error
          ? error.message
          : typeof error === "string"
            ? error
            : "The editor AI bridge failed.",
    },
  });
}

let cachedRegistry: ReturnType<typeof buildCapabilityRegistry> | null = null;
let cachedDigest: ReturnType<typeof buildCapabilityDigest> | null = null;

function capabilities(): unknown {
  if (!cachedRegistry) {
    cachedRegistry = buildCapabilityRegistry({
      editorVersion: editorVersion(),
    });
    cachedDigest = buildCapabilityDigest(cachedRegistry);
  }
  return { registry: cachedRegistry, digest: cachedDigest };
}

function snapshot(): unknown {
  const host = getCommandHost();
  return {
    snapshot: serializeProject(host.project),
    revision: host.revision(),
  };
}

function apply(payload: unknown): unknown {
  if (!payload || typeof payload !== "object") {
    throw new Error("apply requires a { batch } payload.");
  }
  const batch = (payload as { batch?: unknown }).batch;
  if (!batch || typeof batch !== "object") {
    throw new Error("apply requires a command batch.");
  }
  const candidate = batch as Partial<CommandBatch>;
  if (!Array.isArray(candidate.commands)) {
    throw new Error("The command batch has no commands array.");
  }
  return executeCommandBatch(batch as CommandBatch);
}

function validate(): unknown {
  return validateComposition(getCommandHost());
}

async function handle(command: VizzyAiCommand): Promise<void> {
  try {
    if (command.command === "capabilities") {
      reply({ requestId: command.requestId, ok: true, data: capabilities() });
      return;
    }
    if (command.command === "snapshot") {
      reply({ requestId: command.requestId, ok: true, data: snapshot() });
      return;
    }
    if (command.command === "apply") {
      reply({
        requestId: command.requestId,
        ok: true,
        data: apply(command.payload),
      });
      return;
    }
    if (command.command === "validate") {
      reply({ requestId: command.requestId, ok: true, data: validate() });
      return;
    }
    if (command.command === "audio.status") {
      reply({
        requestId: command.requestId,
        ok: true,
        data: readAudioStatus(),
      });
      return;
    }
    if (command.command === "render.probe") {
      reply({
        requestId: command.requestId,
        ok: true,
        data: await probeRender(),
      });
      return;
    }
    fail(command.requestId, "AI_COMMAND_UNKNOWN", command.command);
  } catch (error) {
    fail(
      command.requestId,
      error instanceof SyntaxError ? "AI_PAYLOAD_INVALID" : "AI_BRIDGE_ERROR",
      error,
    );
  }
}

if (bridge) {
  bridge.onCommand((command) => {
    if (command.type !== "ai-command") return;
    void handle(command);
  });
}

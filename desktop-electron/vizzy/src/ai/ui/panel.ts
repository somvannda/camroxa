/**
 * AI Studio panel shell (AIS-202).
 *
 * Pure editor-side view: transcript, stage progress, composer and result
 * actions. It owns no transport and no composition logic. AIS-203 registers the
 * submit/stop handlers; events call the public handle methods.
 */
import { icon } from "../../ui/icons";

export type AiMessageRole = "user" | "assistant" | "system";
export type AiStatus = "ready" | "working" | "error" | "stopped";
export type AiStageStatus = "pending" | "active" | "done" | "error";
export type AiMode = "modify" | "generate";

export interface AiMessage {
  id: string;
  role: AiMessageRole;
  text: string;
  at: number;
}

export interface AiStage {
  id: string;
  label: string;
  status: AiStageStatus;
  detail?: string;
}

export interface AiPromptPayload {
  prompt: string;
  style: string;
  aspect: string;
  resolution: string;
  mode: AiMode;
  scope: string | null;
  referenceFile: File | null;
}

export interface AiResultActions {
  undo?: () => void;
  saveTemplate?: () => void;
  repair?: () => void;
  report?: () => void;
}

export interface AiPanelHandle {
  readonly element: HTMLElement;
  addMessage(role: AiMessageRole, text: string): AiMessage;
  clearMessages(): void;
  setStages(stages: readonly AiStage[]): void;
  setBusy(busy: boolean): void;
  setStatus(status: AiStatus, label?: string): void;
  setScope(label: string | null): void;
  setNotice(text: string | null): void;
  setMode(mode: AiMode): void;
  setResultActions(visible: boolean, actions?: AiResultActions): void;
  setPrompt(value: string): void;
  focus(): void;
  onSubmit(handler: ((payload: AiPromptPayload) => void | Promise<void>) | null): void;
  onStop(handler: (() => void) | null): void;
  onNewChat(handler: (() => void) | null): void;
  isBusy(): boolean;
}

const EXAMPLE_PROMPTS = [
  "Cyberpunk EDM visualizer with a black supercar and a circular spectrum",
  "Minimal vinyl player with warm grain and a mirrored waveform",
  "Neon city background, centered album art, particles on the beat",
];

function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function iconButton(name: Parameters<typeof icon>[0], label: string): HTMLButtonElement {
  const button = element("button", "icon ai-icon-button");
  button.type = "button";
  button.title = label;
  button.setAttribute("aria-label", label);
  button.append(icon(name, 15));
  return button;
}

function createSelect(
  id: string,
  label: string,
  values: readonly string[],
): HTMLSelectElement {
  const select = element("select", "ai-select");
  select.id = id;
  select.title = label;
  select.setAttribute("aria-label", label);
  for (const value of values) {
    const option = element("option", undefined, value);
    option.value = value;
    select.append(option);
  }
  return select;
}

export function mountAiPanel(container: HTMLElement): AiPanelHandle {
  container.replaceChildren();
  container.dataset.busy = "false";
  container.dataset.status = "ready";

  const head = element("div", "panel-head ai-panel-head");
  const titleWrap = element("div", "ai-title-wrap");
  const statusDot = element("span", "ai-status-dot");
  const title = element("span", "panel-title", "AI Studio");
  const statusLabel = element("span", "ai-status-label", "Ready");
  titleWrap.append(statusDot, title, statusLabel);

  const headActions = element("div", "head-actions ai-head-actions");
  const newChat = iconButton("add", "New chat");
  newChat.id = "ai-new-chat";
  const collapse = iconButton("expand_more", "Collapse AI Studio");
  collapse.id = "ai-collapse";
  headActions.append(newChat, collapse);
  head.append(titleWrap, headActions);

  const transcript = element("div", "ai-transcript");
  transcript.id = "ai-transcript";
  transcript.setAttribute("role", "log");
  transcript.setAttribute("aria-live", "polite");
  transcript.setAttribute("aria-label", "AI conversation");

  const empty = element("div", "ai-empty");
  empty.append(
    element(
      "p",
      "ai-empty-title",
      "Describe the visualizer. Watch it build in the preview.",
    ),
    element(
      "p",
      "ai-empty-copy",
      "The AI creates native layers, effects, spectrum and audio reactions you can keep editing.",
    ),
  );
  const chips = element("div", "ai-examples");
  for (const prompt of EXAMPLE_PROMPTS) {
    const chip = element("button", "ai-example", prompt);
    chip.type = "button";
    chip.addEventListener("click", () => {
      promptInput.value = prompt;
      syncPromptState();
      promptInput.focus();
    });
    chips.append(chip);
  }
  empty.append(chips);
  transcript.append(empty);

  const progress = element("section", "ai-progress");
  progress.hidden = true;
  progress.id = "ai-progress";
  const progressHead = element("div", "ai-progress-head");
  const progressTitle = element("span", "ai-progress-title", "Building");
  const progressCount = element("span", "ai-progress-count", "");
  progressHead.append(progressTitle, progressCount);
  const stageList = element("ol", "ai-stages");
  progress.append(progressHead, stageList);

  const composer = element("form", "ai-composer");
  composer.id = "ai-composer";
  const promptLabel = element("label", "ai-composer-label", "Prompt");
  promptLabel.htmlFor = "ai-prompt";
  const promptInput = element("textarea", "ai-prompt");
  promptInput.id = "ai-prompt";
  promptInput.rows = 3;
  promptInput.placeholder =
    "A neon cyberpunk visualizer with a black supercar, circular spectrum and smoke…";
  promptInput.spellcheck = false;

  const options = element("div", "ai-options");
  const style = createSelect("ai-style", "Visual style", [
    "Cinematic",
    "Neon",
    "Minimal",
    "Abstract",
    "Retro",
    "Editorial",
  ]);
  const aspect = createSelect("ai-aspect", "Aspect ratio", ["16:9", "9:16", "1:1"]);
  const resolution = createSelect("ai-resolution", "Resolution", ["720", "1080"]);
  options.append(style, aspect, resolution);

  const scopeRow = element("div", "ai-scope-row");
  const scopeChip = element("button", "ai-scope", "Whole composition");
  scopeChip.type = "button";
  scopeChip.title = "The prompt applies to the whole composition";
  const modeWrap = element("div", "ai-mode-toggle");
  const modifyButton = element("button", "ai-mode active", "Modify");
  const generateButton = element("button", "ai-mode", "New");
  modifyButton.type = "button";
  generateButton.type = "button";
  modifyButton.setAttribute("aria-pressed", "true");
  generateButton.setAttribute("aria-pressed", "false");
  modeWrap.append(modifyButton, generateButton);
  scopeRow.append(scopeChip, modeWrap);

  const referenceInput = element("input", "ai-reference-input");
  referenceInput.type = "file";
  referenceInput.accept = "image/*";
  referenceInput.hidden = true;
  const referenceRow = element("div", "ai-reference-row");
  const referenceButton = element("button", "ai-reference-button", "Attach reference");
  referenceButton.type = "button";
  const referenceName = element("span", "ai-reference-name", "");
  const referenceClear = element("button", "ai-reference-clear", "Remove");
  referenceClear.type = "button";
  referenceClear.hidden = true;
  referenceRow.append(referenceButton, referenceName, referenceClear);

  const actions = element("div", "ai-composer-actions");
  const hint = element("span", "ai-shortcut", "Enter to send · Shift+Enter for a line");
  const send = element("button", "ai-send", "Generate");
  send.type = "submit";
  send.id = "ai-send";
  const stop = element("button", "ai-stop", "Stop");
  stop.type = "button";
  stop.id = "ai-stop";
  stop.hidden = true;
  actions.append(hint, stop, send);

  composer.append(
    promptLabel,
    promptInput,
    options,
    scopeRow,
    referenceRow,
    actions,
    referenceInput,
  );

  const resultActions = element("div", "ai-result-actions");
  resultActions.hidden = true;
  const undo = element("button", "ai-result-button", "Undo AI build");
  undo.type = "button";
  const saveTemplate = element("button", "ai-result-button", "Save as template");
  saveTemplate.type = "button";
  const repair = element("button", "ai-result-button", "Apply AI fixes");
  repair.type = "button";
  repair.hidden = true;
  const report = element("button", "ai-result-button", "Build JSON");
  report.type = "button";
  report.hidden = true;
  resultActions.append(undo, saveTemplate, repair, report);

  const notice = element("div", "ai-notice");
  notice.id = "ai-notice";
  notice.hidden = true;
  notice.setAttribute("role", "status");

  container.append(head, notice, transcript, progress, composer, resultActions);

  let messages: AiMessage[] = [];
  let stages: AiStage[] = [];
  let busy = false;
  let mode: AiMode = "modify";
  let scope: string | null = null;
  let referenceFile: File | null = null;
  let submitHandler: ((payload: AiPromptPayload) => void | Promise<void>) | null = null;
  let stopHandler: (() => void) | null = null;
  let newChatHandler: (() => void) | null = null;
  let resultUndo: (() => void) | null = null;
  let resultSaveTemplate: (() => void) | null = null;
  let resultRepair: (() => void) | null = null;
  let resultReport: (() => void) | null = null;
  let messageSeq = 0;
  let expanded = true;

  function setStatus(status: AiStatus, label?: string): void {
    container.dataset.status = status;
    statusLabel.textContent =
      label ??
      (status === "ready"
        ? "Ready"
        : status === "working"
          ? "Working"
          : status === "error"
            ? "Needs attention"
            : "Stopped");
  }

  function syncPromptState(): void {
    send.disabled = busy || promptInput.value.trim().length === 0;
    send.textContent = mode === "generate" ? "Create" : "Generate";
    promptInput.disabled = busy;
    style.disabled = busy;
    aspect.disabled = busy;
    resolution.disabled = busy;
    referenceButton.disabled = busy;
    modifyButton.disabled = busy;
    generateButton.disabled = busy;
    newChat.disabled = busy;
  }

  function syncMode(): void {
    modifyButton.classList.toggle("active", mode === "modify");
    generateButton.classList.toggle("active", mode === "generate");
    modifyButton.setAttribute("aria-pressed", String(mode === "modify"));
    generateButton.setAttribute("aria-pressed", String(mode === "generate"));
    syncPromptState();
  }

  function syncScope(): void {
    scopeChip.textContent = scope ?? "Whole composition";
    scopeChip.classList.toggle("scoped", Boolean(scope));
    scopeChip.title = scope
      ? `The prompt is scoped to ${scope}`
      : "The prompt applies to the whole composition";
  }

  function renderEmpty(): void {
    const hasMessages = messages.length > 0;
    empty.hidden = hasMessages;
  }

  function addMessage(role: AiMessageRole, text: string): AiMessage {
    messageSeq += 1;
    const message: AiMessage = {
      id: `ai-message-${messageSeq}`,
      role,
      text,
      at: Date.now(),
    };
    messages.push(message);
    const row = element("div", `ai-message ai-message-${role}`);
    const meta = element(
      "div",
      "ai-message-meta",
      role === "user" ? "You" : role === "assistant" ? "AI Studio" : "System",
    );
    const copy = element("button", "ai-message-copy", "Copy");
    copy.type = "button";
    copy.title = "Copy this message";
    copy.addEventListener("click", () => {
      void (async () => {
        try {
          await navigator.clipboard.writeText(text);
        } catch {
          const area = element("textarea");
          area.value = text;
          area.style.position = "fixed";
          area.style.opacity = "0";
          document.body.append(area);
          area.select();
          document.execCommand("copy");
          area.remove();
        }
        copy.textContent = "Copied";
        window.setTimeout(() => {
          copy.textContent = "Copy";
        }, 1200);
      })();
    });
    meta.append(copy);
    const body = element("div", "ai-message-body", text);
    row.append(meta, body);
    transcript.append(row);
    renderEmpty();
    transcript.scrollTop = transcript.scrollHeight;
    return message;
  }

  function renderStages(): void {
    stageList.replaceChildren();
    const done = stages.filter((stage) => stage.status === "done").length;
    progress.hidden = stages.length === 0;
    progressCount.textContent = stages.length > 0 ? `${done}/${stages.length}` : "";
    for (const stage of stages) {
      const row = element("li", `ai-stage ai-stage-${stage.status}`);
      const dot = element("span", "ai-stage-dot");
      const label = element("span", "ai-stage-label", stage.label);
      row.append(dot, label);
      if (stage.detail) row.append(element("span", "ai-stage-detail", stage.detail));
      stageList.append(row);
    }
    if (stages.length > 0) {
      const active = stages.find((stage) => stage.status === "active");
      const status = container.dataset.status;
      progressTitle.textContent =
        active?.label ??
        (status === "ready" && done === stages.length
          ? "Build complete"
          : status === "error"
            ? "Build failed"
            : status === "stopped"
              ? "Stopped"
              : "Building");
    }
  }

  function setBusy(next: boolean): void {
    busy = next;
    container.dataset.busy = String(next);
    transcript.classList.toggle("is-busy", next);
    stop.hidden = !next;
    syncPromptState();
    if (next) setStatus("working");
    else if (container.dataset.status === "working") setStatus("ready");
  }

  function setStages(next: readonly AiStage[]): void {
    stages = [...next];
    renderStages();
  }

  function setMode(next: AiMode): void {
    mode = next;
    syncMode();
  }

  function setScope(label: string | null): void {
    scope = label;
    syncScope();
  }

  function setNotice(text: string | null): void {
    notice.hidden = !text;
    notice.textContent = text ?? "";
  }

  function setResultActions(visible: boolean, actions?: AiResultActions): void {
    if (actions) {
      resultUndo = actions.undo ?? resultUndo;
      resultSaveTemplate = actions.saveTemplate ?? resultSaveTemplate;
      resultRepair = actions.repair ?? resultRepair;
      resultReport = actions.report ?? resultReport;
    } else if (!visible) {
      resultUndo = null;
      resultSaveTemplate = null;
      resultRepair = null;
      resultReport = null;
    }
    saveTemplate.hidden = !resultSaveTemplate;
    undo.hidden = !resultUndo;
    repair.hidden = !resultRepair;
    report.hidden = !resultReport;
    resultActions.hidden =
      !visible ||
      (!resultUndo && !resultSaveTemplate && !resultRepair && !resultReport);
  }

  function clearMessages(): void {
    messages = [];
    for (const row of [...transcript.querySelectorAll(".ai-message")]) row.remove();
    renderEmpty();
    resultActions.hidden = true;
  }

  function setPrompt(value: string): void {
    promptInput.value = value;
    syncPromptState();
  }

  function submit(): void {
    const prompt = promptInput.value.trim();
    if (!prompt || busy) return;
    addMessage("user", prompt);
    promptInput.value = "";
    syncPromptState();
    const payload: AiPromptPayload = {
      prompt,
      style: style.value,
      aspect: aspect.value,
      resolution: resolution.value,
      mode,
      scope,
      referenceFile,
    };
    if (!submitHandler) {
      addMessage(
        "system",
        "The AI backend is not connected yet. The panel shell is ready for the orchestration layer.",
      );
      return;
    }
    try {
      void Promise.resolve(submitHandler(payload)).catch((error: unknown) => {
        setBusy(false);
        setStatus("error");
        addMessage(
          "system",
          error instanceof Error ? error.message : "The AI request failed.",
        );
      });
    } catch (error) {
      setBusy(false);
      setStatus("error");
      addMessage(
        "system",
        error instanceof Error ? error.message : "The AI request failed.",
      );
    }
  }

  promptInput.addEventListener("input", () => {
    syncPromptState();
    promptInput.style.height = "auto";
    promptInput.style.height = `${Math.min(132, promptInput.scrollHeight)}px`;
  });
  promptInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  });
  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });
  stop.addEventListener("click", () => {
    stopHandler?.();
    setStatus("stopped", "Stopping…");
  });
  modifyButton.addEventListener("click", () => setMode("modify"));
  generateButton.addEventListener("click", () => setMode("generate"));
  newChat.addEventListener("click", () => {
    if (busy) return;
    clearMessages();
    setStages([]);
    setResultActions(false);
    setStatus("ready");
    newChatHandler?.();
    promptInput.focus();
  });
  collapse.addEventListener("click", () => {
    expanded = !expanded;
    container.classList.toggle("ai-collapsed", !expanded);
    collapse.title = expanded ? "Collapse AI Studio" : "Expand AI Studio";
    collapse.setAttribute("aria-label", collapse.title);
    collapse.setAttribute("aria-expanded", String(expanded));
    collapse.style.transform = expanded ? "" : "rotate(180deg)";
    try {
      localStorage.setItem("studio:aiPanelCollapsed", String(!expanded));
    } catch {
      /* storage may be unavailable */
    }
    if (expanded) {
      try {
        const saved = Number(localStorage.getItem("studio:aiPanelHeight") ?? "");
        if (Number.isFinite(saved) && saved > 0) {
          container.closest<HTMLElement>("#app")?.style.setProperty(
            "--ai-panel-h",
            `${saved}px`,
          );
        }
      } catch {
        /* storage may be unavailable */
      }
    }
  });
  referenceButton.addEventListener("click", () => referenceInput.click());
  referenceInput.addEventListener("change", () => {
    referenceFile = referenceInput.files?.[0] ?? null;
    referenceName.textContent = referenceFile?.name ?? "";
    referenceClear.hidden = !referenceFile;
  });
  referenceClear.addEventListener("click", () => {
    referenceFile = null;
    referenceInput.value = "";
    referenceName.textContent = "";
    referenceClear.hidden = true;
  });
  undo.addEventListener("click", () => {
    resultUndo?.();
    setResultActions(false);
    setStatus("ready", "Reverted");
  });
  saveTemplate.addEventListener("click", () => resultSaveTemplate?.());
  repair.addEventListener("click", () => {
    try {
      resultRepair?.();
    } catch (error) {
      setStatus("error");
      addMessage(
        "system",
        error instanceof Error ? error.message : "The quality fixes could not be applied.",
      );
    }
  });
  report.addEventListener("click", () => {
    try {
      resultReport?.();
    } catch (error) {
      addMessage(
        "system",
        error instanceof Error ? error.message : "The build report could not be opened.",
      );
    }
  });
  try {
    const collapsed = localStorage.getItem("studio:aiPanelCollapsed") === "true";
    if (collapsed) {
      expanded = false;
      container.classList.add("ai-collapsed");
      collapse.style.transform = "rotate(180deg)";
      collapse.setAttribute("aria-expanded", "false");
    }
  } catch {
    /* storage may be unavailable */
  }

  syncPromptState();
  syncMode();
  syncScope();
  renderStages();
  renderEmpty();

  return {
    element: container,
    addMessage,
    clearMessages,
    setStages,
    setBusy,
    setStatus,
    setScope,
    setNotice,
    setMode,
    setResultActions,
    setPrompt,
    focus: () => promptInput.focus(),
    onSubmit(handler) {
      submitHandler = handler;
    },
    onStop(handler) {
      stopHandler = handler;
    },
    onNewChat(handler) {
      newChatHandler = handler;
    },
    isBusy: () => busy,
  };
}

let mounted: AiPanelHandle | null = null;

export function getAiPanel(): AiPanelHandle | null {
  return mounted;
}

const container = document.querySelector<HTMLElement>("#ai-panel");
if (container) {
  mounted = mountAiPanel(container);
}

/**
 * Full-page AI Studio workspace.
 *
 * The editor's right-hand panel is deliberately narrow. This page promotes the
 * same AI panel (same state, same handlers) to a full workspace with the live
 * preview beside it. Opening moves the panel and the stage into the page;
 * closing puts them back where the editor grid expects them.
 *
 * The markup is built here, not in `index.html`, because that file is generated
 * by `scripts/sync-vizzy.mjs`.
 */
import { icon } from "../../ui/icons";
import { getAiPanel } from "./panel";

interface RestorePoint {
  parent: Node;
  next: Node | null;
}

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

function buildPage(): {
  page: HTMLElement;
  panelSlot: HTMLElement;
  stageSlot: HTMLElement;
  timelineSlot: HTMLElement;
  closeButton: HTMLButtonElement;
} {
  const page = element("section");
  page.id = "ai-studio-page";
  page.hidden = true;
  page.setAttribute("aria-label", "AI Studio workspace");

  const head = element("header", "ai-page-head");
  const heading = element("div", "ai-page-heading");
  heading.append(
    element("span", "ai-page-kicker", "CAMXORA"),
    element("h1", "ai-page-title", "AI Studio"),
    element("span", "ai-page-sub", "Describe it. Watch it build. Keep editing."),
  );
  const actions = element("div", "ai-page-actions");
  const closeButton = element("button", "ai-page-button", "Back to editor");
  closeButton.type = "button";
  closeButton.id = "ai-page-close";
  actions.append(closeButton);
  head.append(heading, actions);

  const body = element("div");
  body.id = "ai-page-body";
  const panelSlot = element("div");
  panelSlot.id = "ai-page-panel";
  const stageSlot = element("div");
  stageSlot.id = "ai-page-stage";
  const timelineSlot = element("div");
  timelineSlot.id = "ai-page-timeline";
  body.append(panelSlot, stageSlot, timelineSlot);

  page.append(head, body);
  document.body.append(page);
  return { page, panelSlot, stageSlot, timelineSlot, closeButton };
}

function buildRailButton(): HTMLButtonElement {
  const button = element("button", "rail-item rail-ai");
  button.type = "button";
  button.id = "rail-ai-studio";
  button.title = "Open the full AI Studio workspace";
  const iconWrap = element("span", "rail-icon");
  iconWrap.append(icon("auto_awesome", 16));
  button.append(iconWrap, element("span", undefined, "AI Studio"));
  document.querySelector("#rail")?.append(button);
  return button;
}

const panel = getAiPanel();
const stage = document.querySelector<HTMLElement>("#stage-wrap");
const timeline = document.querySelector<HTMLElement>("#timeline-wrap");
const { page, panelSlot, stageSlot, timelineSlot, closeButton } = buildPage();
const openButton = buildRailButton();

let panelHome: RestorePoint | null = null;
let stageHome: RestorePoint | null = null;
let timelineHome: RestorePoint | null = null;

function isOpen(): boolean {
  return !page.hidden;
}

function restore(node: HTMLElement, point: RestorePoint | null): void {
  if (!point) return;
  point.parent.insertBefore(node, point.next);
}

function openPage(): void {
  if (!panel || isOpen()) return;
  if (panel.element.parentElement) {
    panelHome = {
      parent: panel.element.parentElement,
      next: panel.element.nextSibling,
    };
  }
  if (stage?.parentElement) {
    stageHome = { parent: stage.parentElement, next: stage.nextSibling };
  }
  if (timeline?.parentElement) {
    timelineHome = { parent: timeline.parentElement, next: timeline.nextSibling };
  }
  // A collapsed panel hides the composer; the page always needs it.
  if (panel.element.classList.contains("ai-collapsed")) {
    panel.element.querySelector<HTMLButtonElement>("#ai-collapse")?.click();
  }

  panel.element.dataset.layout = "page";
  panelSlot.append(panel.element);
  if (stage) stageSlot.append(stage);
  if (timeline) timelineSlot.append(timeline);

  page.hidden = false;
  document.body.classList.add("ai-page-open");
  // The stage renderer observes its parent; a resize pass re-fits the canvas.
  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  panel.focus();
}

function closePage(notifyHost = false): void {
  if (!panel || !isOpen()) return;
  panel.element.removeAttribute("data-layout");
  restore(panel.element, panelHome);
  if (stage) restore(stage, stageHome);
  if (timeline) restore(timeline, timelineHome);
  panelHome = null;
  stageHome = null;
  timelineHome = null;

  page.hidden = true;
  document.body.classList.remove("ai-page-open");
  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  if (notifyHost) {
    (
      globalThis as { camxoraVizzy?: { aiStudioClosed?: () => void } }
    ).camxoraVizzy?.aiStudioClosed?.();
  }
}

openButton.addEventListener("click", openPage);
closeButton.addEventListener("click", () => closePage(true));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && isOpen()) {
    event.preventDefault();
    closePage(true);
  }
});

// The editor publishes `openAiStudio` for menus and host shortcuts.
(globalThis as { openAiStudio?: () => void }).openAiStudio = openPage;
(globalThis as { closeAiStudio?: () => void }).closeAiStudio = () => closePage(false);

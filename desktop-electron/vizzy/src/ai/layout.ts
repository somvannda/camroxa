/**
 * AI Studio layout controller (AIS-201).
 *
 * Persists the composition ↔ AI chat split and keeps it usable when the window
 * is resized. The grid itself lives in `ai.css`; this module only writes the
 * `--ai-panel-h` variable.
 */
const STORAGE_KEY = "studio:aiLayout";
const MIN_HEIGHT = 180;

const app = document.querySelector<HTMLElement>("#app");
const aiPanel = document.querySelector<HTMLElement>("#ai-panel");
const split = document.querySelector<HTMLElement>("#ai-split");

/**
 * Keep the rail as a direct grid child so layout 1 can place it in the top strip
 * (the editor's hidden topbar row). Other presets keep their original area.
 */
const rail = document.querySelector<HTMLElement>("#rail");
const leftColumn = document.querySelector<HTMLElement>("#left-column");
if (app && rail && leftColumn && rail.parentElement !== app) {
  app.insertBefore(rail, leftColumn);
}

function clamp(value: number): number {
  const max = Math.max(MIN_HEIGHT + 80, window.innerHeight - 260);
  return Math.min(max, Math.max(MIN_HEIGHT, Math.round(value)));
}

function readSavedHeight(): number | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw) as { panelHeight?: unknown };
    return typeof saved.panelHeight === "number" && Number.isFinite(saved.panelHeight)
      ? clamp(saved.panelHeight)
      : null;
  } catch {
    return null;
  }
}

function saveHeight(value: number): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ panelHeight: clamp(value) }));
  } catch {
    /* storage may be unavailable */
  }
}

function setHeight(value: number): number {
  if (!app) return value;
  const next = clamp(value);
  app.style.setProperty("--ai-panel-h", `${next}px`);
  return next;
}

if (app && aiPanel && split) {
  const saved = readSavedHeight();
  if (saved !== null) setHeight(saved);

  let startY = 0;
  let startHeight = 0;
  let active = false;

  const move = (event: PointerEvent): void => {
    if (!active) return;
    // Dragging up grows the AI panel; dragging down grows the composition.
    setHeight(startHeight + (startY - event.clientY));
  };

  const up = (): void => {
    if (!active) return;
    active = false;
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    const current = Number.parseFloat(
      getComputedStyle(app).getPropertyValue("--ai-panel-h"),
    );
    if (Number.isFinite(current)) saveHeight(current);
  };

  split.addEventListener("pointerdown", (event) => {
    if (document.querySelector("#app")?.classList.contains("layout-locked")) return;
    event.preventDefault();
    active = true;
    startY = event.clientY;
    startHeight = aiPanel.getBoundingClientRect().height;
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  });

  window.addEventListener("resize", () => {
    const current = Number.parseFloat(
      getComputedStyle(app).getPropertyValue("--ai-panel-h"),
    );
    if (Number.isFinite(current)) setHeight(current);
  });
}

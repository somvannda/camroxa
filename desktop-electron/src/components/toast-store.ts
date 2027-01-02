import { create } from "zustand";

type ToastTone = "info" | "success" | "warning" | "danger";

export interface ToastAction {
  label: string;
  onClick: () => void;
}

export interface ToastOptions {
  /** One live toast per key; a repeated error updates it instead of stacking. */
  key?: string;
  action?: ToastAction;
}

export interface ToastItem {
  id: string;
  message: string;
  tone: ToastTone;
  key?: string;
  action?: ToastAction;
}

export interface ToastRecord extends ToastItem {
  at: number;
}

interface ToastState {
  items: ToastItem[];
  history: ToastRecord[];
  unread: number;
  panelOpen: boolean;
  setPanelOpen: (open: boolean) => void;
  push: (
    message: string,
    tone?: ToastTone,
    durationMs?: number,
    options?: ToastOptions,
  ) => string;
  dismiss: (id: string) => void;
  markAllRead: () => void;
  clearHistory: () => void;
}

const HISTORY_LIMIT = 40;

/** One dismiss timer per visible toast; a replaced message restarts it. */
const timers = new Map<string, ReturnType<typeof setTimeout>>();

function clearTimer(id: string): void {
  const timer = timers.get(id);
  if (timer !== undefined) clearTimeout(timer);
  timers.delete(id);
}

export const useToastStore = create<ToastState>((set, get) => ({
  items: [],
  history: [],
  unread: 0,
  panelOpen: false,
  setPanelOpen: (open) => set({ panelOpen: open }),
  push: (message, tone = "info", durationMs = 4000, options = {}) => {
    const { key, action } = options;
    if (key) {
      const existing = get().items.find((item) => item.key === key);
      if (existing) {
        const changed = existing.message !== message;
        const record: ToastRecord = {
          id: existing.id,
          message,
          tone,
          key,
          action,
          at: Date.now(),
        };
        set({
          items: get().items.map((item) =>
            item.id === existing.id ? { ...item, message, tone, action } : item,
          ),
          // The replaced message is old news; the result belongs in the history.
          ...(changed
            ? {
                history: [
                  record,
                  ...get().history.filter((item) => item.id !== existing.id),
                ].slice(0, HISTORY_LIMIT),
                unread: get().history.some((item) => item.id === existing.id)
                  ? Math.max(1, get().unread)
                  : get().unread + 1,
              }
            : {}),
        });
        arm(existing.id, durationMs);
        return existing.id;
      }
    }
    const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
    const record: ToastRecord = { id, message, tone, key, action, at: Date.now() };
    set({
      items: [...get().items, { id, message, tone, key, action }],
      history: [record, ...get().history].slice(0, HISTORY_LIMIT),
      unread: get().unread + 1,
    });
    arm(id, durationMs);
    return id;
  },
  dismiss: (id) => {
    clearTimer(id);
    set({ items: get().items.filter((item) => item.id !== id) });
  },
  markAllRead: () => set({ unread: 0 }),
  clearHistory: () => set({ history: [], unread: 0 }),
}));

function arm(id: string, durationMs: number): void {
  clearTimer(id);
  if (durationMs <= 0) return;
  timers.set(
    id,
    setTimeout(() => useToastStore.getState().dismiss(id), durationMs),
  );
}

export function toast(
  message: string,
  tone: ToastTone = "info",
  durationMs = 4000,
  options?: ToastOptions,
): string {
  return useToastStore.getState().push(message, tone, durationMs, options);
}

// Re-export the icon map so the viewport and the notifications panel share it.
export const TOAST_ICONS: Record<ToastTone, string> = {
  info: "fa-circle-info",
  success: "fa-circle-check",
  warning: "fa-triangle-exclamation",
  danger: "fa-triangle-exclamation",
};

export const TOAST_TEXT: Record<ToastTone, string> = {
  info: "text-info",
  success: "text-success",
  warning: "text-warning",
  danger: "text-danger",
};

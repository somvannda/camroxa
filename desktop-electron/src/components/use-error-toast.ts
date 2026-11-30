import { useEffect, useRef } from "react";
import { useToastStore, type ToastAction } from "./toast-store";

type ToastTone = "info" | "success" | "warning" | "danger";

/**
 * Surface a page-level error in the notification system instead of an inline
 * banner.
 *
 * - one live toast per key, updated rather than stacked by a polling page;
 * - the toast lives until dismissed (an error should not vanish after 4 s);
 * - it is removed when the page unmounts or the error clears;
 * - an optional Retry action keeps the banner's affordance.
 */
export function useErrorToast(
  message: string | null | undefined,
  options: {
    key: string;
    tone?: ToastTone;
    action?: ToastAction;
    durationMs?: number;
  },
): void {
  const idRef = useRef<string | null>(null);
  const actionRef = useRef(options.action);
  actionRef.current = options.action;
  const push = useToastStore((state) => state.push);
  const dismiss = useToastStore((state) => state.dismiss);
  const tone = options.tone ?? "danger";
  const duration = options.durationMs ?? 0;

  useEffect(() => {
    if (!message) {
      if (idRef.current) {
        dismiss(idRef.current);
        idRef.current = null;
      }
      return;
    }
    idRef.current = push(message, tone, duration, {
      key: options.key,
      action: actionRef.current,
    });
  }, [dismiss, duration, message, options.key, push, tone]);

  // Leaving the page must not leave its error behind in the corner.
  useEffect(
    () => () => {
      if (idRef.current) dismiss(idRef.current);
      idRef.current = null;
    },
    [dismiss],
  );
}

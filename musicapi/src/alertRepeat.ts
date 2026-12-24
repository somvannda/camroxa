/**
 * Scheduling decision for repeated ops alerts.
 *
 * `syncAlertState` notifies Telegram when an alert is first raised, when its
 * severity changes, and then periodically while it stays active so an ongoing
 * incident (e.g. a drained 2Captcha balance) keeps reminding operators until
 * someone tops up or fixes it.
 */
export interface AlertNotificationState {
  severity: string;
  /** Epoch ms when the last alert notification (initial or reminder) was sent. */
  lastSentAt: number;
}

export type AlertNotificationAction = "notify" | "repeat" | "none";

export function nextAlertAction(
  previous: AlertNotificationState | undefined,
  severity: string,
  now: number,
  repeatIntervalMs: number,
): AlertNotificationAction {
  if (!previous) return "notify";
  if (previous.severity !== severity) return "notify";
  if (repeatIntervalMs > 0 && now - previous.lastSentAt >= repeatIntervalMs) return "repeat";
  return "none";
}

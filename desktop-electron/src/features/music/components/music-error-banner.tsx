import { useErrorToast } from "../../../components/use-error-toast";

/**
 * Kept as a call-site marker; the message renders in the notification corner.
 * The component only mounts while the error exists, so unmounting dismisses it.
 */
export function MusicErrorBanner({
  message,
  onDismiss,
}: {
  message: string;
  onDismiss?: () => void;
}) {
  useErrorToast(message, {
    key: "music-error",
    action: onDismiss ? { label: "Dismiss", onClick: onDismiss } : undefined,
  });
  return null;
}

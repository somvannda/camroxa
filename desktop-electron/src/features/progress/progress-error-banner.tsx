import { useErrorToast } from "../../components/use-error-toast";

interface ProgressErrorBannerProps {
  stale: boolean;
  lastLoadedLabel: string | null;
  onRetry: () => void;
}

export function progressErrorMessage(stale: boolean): string {
  return stale
    ? "Unable to load progress rows. The last loaded rows are still shown. Check your connection and retry."
    : "Unable to load progress rows. No rows are available yet. Check your connection and retry.";
}

/**
 * PG-49: retained rows stay on screen; the error itself lives in the
 * notification corner with a Retry action instead of a page banner.
 */
export function ProgressErrorBanner({
  stale,
  lastLoadedLabel,
  onRetry,
}: ProgressErrorBannerProps) {
  const staleNote = stale && lastLoadedLabel ? ` Stale — last updated ${lastLoadedLabel}.` : "";
  useErrorToast(`${progressErrorMessage(stale)}${staleNote}`, {
    key: "progress-error",
    action: { label: "Retry", onClick: onRetry },
  });
  return null;
}

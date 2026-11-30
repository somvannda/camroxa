import { useErrorToast } from "../../components/use-error-toast";

export const DASHBOARD_ERROR_COPY =
  "Unable to load dashboard statistics right now. The shell still works, but dashboard data " +
  "needs the backend stats endpoint to respond successfully.";

/** Renders in the notification corner; the page keeps its retained KPI cards. */
export function DashboardErrorBanner({
  message = DASHBOARD_ERROR_COPY,
  onRetry,
}: {
  message?: string;
  onRetry?: () => void;
}) {
  useErrorToast(message, {
    key: "dashboard-stats",
    action: onRetry ? { label: "Retry", onClick: onRetry } : undefined,
  });
  return null;
}

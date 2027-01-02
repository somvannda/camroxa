import { useEffect } from "react";
import { toast } from "../../components/toast-store";
import { largeMergeMessage } from "../../../electron/shared/merge-size";

/** Warns on any page when a merged video will be, or is, larger than 10 GB. */
export function LargeMergeNotifier() {
  useEffect(
    () =>
      window.camxora?.pipeline?.onLargeMerge?.((alert) => {
        toast(largeMergeMessage(alert), "warning", 20_000, {
          key: `large-merge-${alert.batchId}-${alert.final ? "final" : "estimate"}`,
        });
      }),
    [],
  );
  return null;
}

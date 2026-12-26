import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "../../components/toast";
import { newMerges } from "./new-merges";

/** Tells the user, on any page, that the upload text for a new album is ready. */
export function MergeNotifier() {
  const navigate = useNavigate();

  useEffect(() => {
    const pipeline = window.camxora?.pipeline;
    if (!pipeline) return;
    let active = true;
    let reading = false;
    let again = false;
    let seen: Map<string, string> | null = null;

    async function check() {
      // Renders fire this event about twice a second; read one at a time.
      if (reading) {
        again = true;
        return;
      }
      reading = true;
      try {
        const response = await pipeline.list();
        if (!active || !response.ok) return;
        const result = newMerges(seen, response.data.batches);
        seen = result.seen;
        if (result.fresh.length > 0) {
          toast("Album merged. Your titles and description are ready to copy.", "success", 10_000, {
            key: "publish-kit-ready",
            action: { label: "Open Publish Kit", onClick: () => navigate("/publish-kit") },
          });
        }
      } catch {
        // The next pipeline event tries again.
      } finally {
        reading = false;
        if (again && active) {
          again = false;
          void check();
        }
      }
    }

    void check();
    const stop = pipeline.onChange(() => void check());
    return () => {
      active = false;
      stop();
    };
    // `navigate` is stable enough here; re-subscribing would forget what was seen.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return null;
}

import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { Icon } from "../../components/icon";
import { useVizzyHost } from "../vizzy/use-vizzy-host";

/**
 * Top-level AI Studio page.
 *
 * The actual workspace lives inside the hosted Vizzy editor (left: transcript
 * and stages, right: prompt composer, centre: live preview). This route owns
 * the shell placement: it attaches the native view over the full content area
 * and tells the editor to open its AI Studio workspace. Closing the workspace
 * inside the editor sends the shell back to /vizzy.
 */
export function AiStudioPage() {
  const { state, containerRef } = useVizzyHost();
  const navigate = useNavigate();

  useEffect(() => {
    if (!state.attached || !state.ready) return;
    let cancelled = false;
    let attempts = 0;

    const open = async (): Promise<void> => {
      while (!cancelled && attempts < 20) {
        const result = await window.camxora.vizzy.openAiStudio();
        if (cancelled || result.ok) return;
        attempts += 1;
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
    };

    void open();
    return () => {
      cancelled = true;
    };
  }, [state.attached, state.ready]);

  useEffect(
    () => window.camxora.vizzy.onAiStudioClosed(() => navigate("/vizzy")),
    [navigate],
  );

  // Leaving the route always restores the regular editor layout, whether the
  // user clicked Back to editor, used the sidebar, or closed the window.
  useEffect(
    () => () => {
      void window.camxora.vizzy.closeAiStudio();
    },
    [],
  );

  return (
    <div className="flex h-full min-h-0 flex-col bg-bg">
      <div
        ref={containerRef}
        className="relative min-h-0 flex-1 overflow-hidden bg-bg"
        data-testid="ai-studio-view-slot"
      >
        {state.attached && state.ready ? null : (
          <div className="flex h-full items-center justify-center gap-3 text-body text-text-muted">
            <span className="h-4 w-4 animate-spin rounded-full border border-accent border-t-transparent" />
            Starting AI Studio
          </div>
        )}
      </div>
      {state.error ? (
        <div className="flex shrink-0 items-center gap-3 border-t border-danger/30 bg-danger-soft px-4 py-2 text-body-sm text-text-primary">
          <Icon name="fa-triangle-exclamation" size={14} className="text-danger" />
          <span className="min-w-0 flex-1 truncate">{state.error}</span>
        </div>
      ) : null}
    </div>
  );
}

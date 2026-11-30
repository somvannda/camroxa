import { useEffect, useRef, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import logoUrl from "../../assets/brand/camxora-logo.svg";
import { Button } from "../../components/button";
import { Card } from "../../components/card";
import { Icon } from "../../components/icon";
import type { UpdateCheckResult, UpdateOffer } from "../../../electron/shared/types";
import { updateProgressText, useUpdateState } from "./use-update-state";

function hasBridge(): boolean {
  return Boolean(window.camxora?.updates);
}

async function openOffer(offer: UpdateOffer): Promise<void> {
  if (!hasBridge()) return;
  await window.camxora.updates.open(offer);
}

export function UpdateGate({ children }: { children: ReactNode }) {
  const check = useQuery<UpdateCheckResult>({
    queryKey: ["update-check"],
    queryFn: async () => {
      if (!hasBridge()) return { currentVersion: "", offer: null };
      const result = await window.camxora.updates.check();
      return result.ok
        ? result.data
        : { currentVersion: "", offer: null, message: result.error.message };
    },
    retry: 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const state = useUpdateState();
  const offer = check.data?.offer ?? null;
  const phase = state?.phase ?? "idle";
  const supported = state?.supported === true;
  const ready = phase === "ready";
  const downloading = phase === "downloading" || phase === "available" || phase === "checking";
  const failed = phase === "error";

  // A blocked app should start its download immediately instead of waiting for
  // the background schedule. One nudge per version/state is enough.
  const nudged = useRef<string | null>(null);
  useEffect(() => {
    if (!offer?.mandatory || !supported) return;
    if (phase !== "idle" && phase !== "error") return;
    const key = `${offer.version}:${phase}`;
    if (nudged.current === key) return;
    nudged.current = key;
    void window.camxora.updates.retry();
  }, [offer?.mandatory, offer?.version, phase, supported]);

  if (!offer) return <>{children}</>;

  if (!offer.mandatory) {
    // Optional updates live in the title bar: download in the background,
    // then show the ready badge without interrupting the workspace.
    return <>{children}</>;
  }

  const version = state?.version ?? offer.version;
  const progress = updateProgressText(state);
  const notes = state?.notes ?? offer.notes;

  return (
    <div className="flex h-full items-center justify-center bg-bg p-8" role="alert">
      <Card className="w-full max-w-xl p-6">
        <div className="flex items-center gap-3">
          <img src={logoUrl} alt="" className="h-9 w-9 rounded-[8px]" />
          <div>
            <p className="text-caption text-text-muted">CAMXORA</p>
            <h1 className="text-subhead font-semibold text-text-primary">Update required</h1>
          </div>
        </div>
        <p className="mt-4 text-body text-text-secondary">
          Camxora {version} is required to continue. Your projects and local files are safe.
        </p>

        {downloading ? (
          <div className="mt-4">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
              <div
                className="h-full rounded-full bg-accent transition-[width]"
                style={{ width: `${Math.max(2, state?.percent ?? 0)}%` }}
              />
            </div>
            <p className="mt-1.5 font-mono text-caption text-text-muted">
              {progress ?? "Preparing the update…"}
            </p>
          </div>
        ) : null}

        {failed && state?.message ? (
          <p className="mt-3 text-meta text-danger" role="status">
            {state.message}
          </p>
        ) : null}

        {notes ? (
          <p className="mt-3 max-h-40 overflow-y-auto rounded-control border border-border bg-surface-2 p-3 text-body-sm text-text-secondary">
            {notes}
          </p>
        ) : null}

        <div className="mt-5 flex flex-wrap items-center gap-2">
          {ready ? (
            <Button
              variant="primary"
              data-testid="update-gate-install"
              onClick={() => void window.camxora.updates.install()}
            >
              <Icon name="fa-rotate-right" size={14} />
              Restart &amp; install
            </Button>
          ) : null}

          {!ready && !downloading && offer.url ? (
            <Button variant="primary" onClick={() => void openOffer(offer)}>
              <Icon name="fa-download" size={14} />
              Download update
            </Button>
          ) : null}

          {!ready && failed && supported ? (
            <Button variant="secondary" onClick={() => void window.camxora.updates.retry()}>
              <Icon name="fa-rotate" size={14} />
              Retry
            </Button>
          ) : null}

          {!ready && !downloading && !offer.url && !supported ? (
            <span className="text-body-sm text-text-muted">
              No download link is published yet. Contact support.
            </span>
          ) : null}

          <Button variant="ghost" onClick={() => window.camxora?.window?.close?.()}>
            Quit
          </Button>
        </div>
      </Card>
    </div>
  );
}

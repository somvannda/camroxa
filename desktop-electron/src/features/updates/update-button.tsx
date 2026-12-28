import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Icon } from "../../components/icon";
import type { UpdateCheckResult, UpdateOffer } from "../../../electron/shared/types";
import { updateProgressText, useUpdateState } from "./use-update-state";

async function checkForUpdate(): Promise<UpdateCheckResult> {
  if (!window.camxora?.updates) return { currentVersion: "", offer: null };
  const result = await window.camxora.updates.check();
  return result.ok ? result.data : { currentVersion: "", offer: null };
}

async function openOffer(offer: UpdateOffer): Promise<void> {
  await window.camxora?.updates?.open(offer);
}

async function installUpdate(): Promise<void> {
  await window.camxora?.updates?.install();
}

async function retryUpdate(): Promise<void> {
  await window.camxora?.updates?.retry();
}

const PILL =
  "flex h-7 items-center gap-1.5 rounded-full bg-accent px-3 text-caption font-semibold text-white shadow-[0_0_14px_rgba(168,85,247,.4)] transition-colors hover:bg-accent-hover";

/** Download progress as a ring that fills up around a small arrow. */
function ProgressRing({ percent }: { percent: number }) {
  const length = 2 * Math.PI * 9;
  const shown = Math.max(4, Math.min(100, percent));
  return (
    <span className="relative flex h-[22px] w-[22px] items-center justify-center text-accent">
      <svg viewBox="0 0 22 22" className="absolute inset-0 -rotate-90" aria-hidden="true">
        <circle cx="11" cy="11" r="9" fill="none" stroke="currentColor" strokeOpacity=".22" strokeWidth="2" />
        <circle
          cx="11"
          cy="11"
          r="9"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeDasharray={length}
          strokeDashoffset={length * (1 - shown / 100)}
          className="transition-[stroke-dashoffset] duration-300"
        />
      </svg>
      <Icon name="fa-arrow-down" size={9} />
    </span>
  );
}

/**
 * Title-bar update affordance.
 *
 * The installer downloads in the background; this only shows a progress ring,
 * then an "Update" button whose popover waits for the user's "Restart & install". When the
 * build cannot self-update (dev checkout or an unpublished feed) it falls back
 * to the manual installer link the old flow used.
 */
export function UpdateButton() {
  const check = useQuery<UpdateCheckResult>({
    queryKey: ["update-check"],
    queryFn: checkForUpdate,
    retry: 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const offer = check.data?.offer ?? null;
  const state = useUpdateState();
  const [open, setOpen] = useState(false);

  const phase = state?.phase ?? "idle";
  const version = state?.version ?? offer?.version ?? null;
  const downloading = phase === "downloading" || phase === "available";
  const ready = phase === "ready";
  const installing = phase === "installing";
  const supported = state?.supported === true;
  const progress = updateProgressText(state);

  if (!ready && !downloading && !installing && !offer) return null;
  if (installing) {
    return (
      <span
        className="flex h-7 w-8 items-center justify-center text-accent"
        title="Restarting to install the update…"
        data-testid="update-installing"
      >
        <Icon name="fa-rotate-right" size={13} className="animate-spin" />
      </span>
    );
  }

  if (!ready && !downloading) {
    // Manual path: no updater in this build, or the feed is not published yet.
    if (!offer?.url) return null;
    return (
      <button
        type="button"
        className={PILL}
        aria-label={`Update ${offer.version} available`}
        title={`Camxora ${offer.version} is available`}
        data-testid="update-button"
        onClick={() => void openOffer(offer)}
      >
        <Icon name="fa-circle-up" size={13} />
        Update
      </button>
    );
  }

  return (
    <div className="relative">
      <button
        type="button"
        className={
          ready
            ? PILL
            : "flex h-7 items-center gap-1.5 rounded-full px-1.5 text-caption font-medium text-text-secondary hover:bg-surface-hover"
        }
        aria-label={ready ? `Update ${version} ready to install` : "Downloading update"}
        aria-expanded={open}
        title={
          ready
            ? `Camxora ${version} is ready — click to install`
            : `Downloading Camxora ${version ?? "update"}${progress ? ` · ${progress}` : ""}`
        }
        data-testid="update-button"
        onClick={() => setOpen((current) => !current)}
      >
        {ready ? (
          <>
            <Icon name="fa-circle-up" size={13} />
            Update
          </>
        ) : (
          <>
            <ProgressRing percent={state?.percent ?? 0} />
            {state && state.percent > 0 ? <span className="tabular-nums">{state.percent}%</span> : null}
          </>
        )}
      </button>

      {open ? (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} aria-hidden="true" />
          <div
            className="absolute right-0 top-9 z-50 w-[320px] rounded-card border border-border bg-surface-1 p-3 shadow-[0_18px_48px_rgba(0,0,0,.5)]"
            role="dialog"
            aria-label="Software update"
            data-testid="update-panel"
          >
            <p className="text-body font-medium text-text-primary">
              {ready ? `Camxora ${version} is ready` : `Downloading Camxora ${version ?? "update"}`}
            </p>
            <p className="mt-1 text-meta text-text-secondary">
              {ready
                ? "Restart to finish installing. Your projects and local files are safe."
                : state?.message ?? "The installer is downloading in the background."}
            </p>

            {!ready ? (
              <div className="mt-3">
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
                  <div
                    className="h-full rounded-full bg-accent transition-[width]"
                    style={{ width: `${Math.max(2, state?.percent ?? 0)}%` }}
                  />
                </div>
                <p className="mt-1 font-mono text-caption text-text-muted">
                  {progress ?? "Starting…"}
                </p>
              </div>
            ) : null}

            {state?.notes ? (
              <p className="mt-3 max-h-24 overflow-y-auto rounded-control border border-border bg-surface-2 p-2 text-body-sm text-text-secondary">
                {state.notes}
              </p>
            ) : null}

            {state?.phase === "error" ? (
              <p className="mt-3 text-meta text-danger">{state.message ?? "Update download failed."}</p>
            ) : null}

            <div className="mt-3 flex items-center justify-end gap-2">
              {ready ? (
                <>
                  <button
                    type="button"
                    className="rounded-control px-2 py-1 text-caption text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                    onClick={() => setOpen(false)}
                  >
                    Later
                  </button>
                  <button
                    type="button"
                    className="rounded-control bg-accent px-2.5 py-1 text-caption font-medium text-white hover:bg-accent-hover"
                    data-testid="update-install"
                    onClick={() => {
                      setOpen(false);
                      void installUpdate();
                    }}
                  >
                    Restart &amp; install
                  </button>
                </>
              ) : (
                <>
                  {state?.phase === "error" ? (
                    <button
                      type="button"
                      className="rounded-control px-2 py-1 text-caption text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                      onClick={() => void retryUpdate()}
                    >
                      Retry
                    </button>
                  ) : null}
                  {!supported && offer?.url ? (
                    <button
                      type="button"
                      className="rounded-control bg-accent px-2.5 py-1 text-caption font-medium text-white hover:bg-accent-hover"
                      onClick={() => void openOffer(offer)}
                    >
                      Download
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="rounded-control px-2 py-1 text-caption text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                      onClick={() => setOpen(false)}
                    >
                      Keep working
                    </button>
                  )}
                </>
              )}
            </div>
          </div>
        </>
      ) : null}
    </div>
  );
}

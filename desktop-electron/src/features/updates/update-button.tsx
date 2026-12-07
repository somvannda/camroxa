import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Icon } from "../../components/icon";
import { classNames } from "../../lib/format";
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

/**
 * Title-bar update affordance.
 *
 * The installer downloads in the background; this only shows progress, then a
 * ready badge whose popover waits for the user's "Restart & install". When the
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
  // The manual link is only for builds that cannot self-update. A supported
  // build must never show it while the background updater is checking or
  // downloading, or the update looks like a click-to-download again.
  const manualOffer =
    state?.supported === false && offer?.url ? offer : null;
  const updaterVisible =
    supported && (downloading || ready || installing || phase === "error");

  if (!updaterVisible && !manualOffer) return null;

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

  if (manualOffer) {
    return (
      <button
        type="button"
        className="relative flex h-7 w-8 items-center justify-center rounded-[6px] text-accent hover:bg-surface-hover"
        aria-label={`Update ${manualOffer.version} available`}
        title={`Camxora ${manualOffer.version} is available`}
        data-testid="update-button"
        onClick={() => void openOffer(manualOffer)}
      >
        <Icon name="fa-download" size={13} />
        <span className="absolute right-1 top-1 h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
      </button>
    );
  }

  const failed = phase === "error";

  return (
    <div className="relative">
      <button
        type="button"
        className={classNames(
          "relative flex h-7 w-8 items-center justify-center rounded-[6px] hover:bg-surface-hover",
          ready ? "text-accent" : failed ? "text-danger" : "text-text-secondary",
        )}
        aria-label={
          ready
            ? `Update ${version} ready to install`
            : failed
              ? "Update failed"
              : "Downloading update"
        }
        aria-expanded={open}
        title={
          ready
            ? `Camxora ${version} is ready — click to install`
            : failed
              ? "Update failed — click to retry"
              : `Downloading Camxora ${version ?? "update"}${progress ? ` · ${progress}` : ""}`
        }
        data-testid="update-button"
        onClick={() => setOpen((current) => !current)}
      >
        <Icon name={failed ? "fa-triangle-exclamation" : "fa-download"} size={13} />
        {ready ? (
          <span className="absolute right-1 top-1 h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
        ) : !failed && state && state.percent > 0 ? (
          <span className="absolute -bottom-0.5 right-0 rounded bg-surface-1 px-0.5 text-[8px] font-semibold leading-none text-accent">
            {state.percent}
          </span>
        ) : null}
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
              {ready
                ? `Camxora ${version} is ready`
                : failed
                  ? "Update failed"
                  : `Downloading Camxora ${version ?? "update"}`}
            </p>
            <p className="mt-1 text-meta text-text-secondary">
              {ready
                ? "Restart to finish installing. Your projects and local files are safe."
                : failed
                  ? "The background update failed. Retry to download it again."
                  : (state?.message ?? "The installer is downloading in the background.")}
            </p>

            {!ready && !failed ? (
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

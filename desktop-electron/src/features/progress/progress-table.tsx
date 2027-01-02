import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Icon } from "../../components/icon";
import { Button } from "../../components/button";
import { Card } from "../../components/card";
import { Badge } from "../../components/status";
import { TBody, TD, TH, THead, TR } from "../../components/table";
import { classNames } from "../../lib/format";
import {
  PIPELINE_MISSING,
  channelCellText,
  imageCellText,
  localStageDisplay,
  localVideoState,
  musicCellText,
  progressPercent,
  relativeTime,
  rowKey,
  runDateLabel,
  statusBadgeTone,
  updatedCellText,
  youtubeCellText,
  type ProgressTone,
} from "./progress-format";
import type { ProgressRow } from "./progress-types";
import type { PipelineSnapshot } from "../../../electron/shared/types";
import type { ForceRequest } from "./use-video-pipeline";
import { localVideoForRow, type LocalVideoSummary } from "./progress-local-video";

const COLUMNS = [
  "Run Date",
  "Channel",
  "Album",
  "Stage",
  "Progress",
  "Music",
  "Image",
  "Video (Render)",
  "Merge",
  "YouTube",
  "Updated",
];

interface ProgressTableProps {
  rows: ProgressRow[];
  loading: boolean;
  selectedKey: string | null;
  manualMode: boolean;
  onSelect: (row: ProgressRow) => void;
  onOpenExternal: (url: string) => void;
  onClearFilters: () => void;
  /** Local durable render queue, folded into the Video/Merge cells. */
  pipeline?: PipelineSnapshot | null;
  onOpenFolder?: (path: string) => void;
  onReveal?: (path: string) => void;
  onCopy?: (text: string) => void;
  onRetryImage?: (row: ProgressRow) => void;
  onRetryDrafts?: (row: ProgressRow) => void;
  onRetrySuno?: (row: ProgressRow) => void;
  onDownloadMissing?: (row: ProgressRow) => void;
  onChangeRunFolder?: (row: ProgressRow) => void;
  onUpload?: (row: ProgressRow) => void;
  onDeleteBatch?: (row: ProgressRow) => void;
  onPipelineCancel?: (jobIds: string[]) => void;
  onPipelineClear?: () => void;
  onPipelineMerge?: (batchId: string) => void;
  onPipelineRetry?: (batchId: string) => void;
  onPipelineStart?: () => void;
  onPipelineForce?: (request: ForceRequest) => void;
  manualFolderFor?: (row: ProgressRow) => string | null;
}

function SubLine({ children }: { children: string }) {
  return <p className="mt-0.5 truncate text-caption text-text-muted">{children}</p>;
}

function SkeletonRows() {
  return (
    <>
      {Array.from({ length: 8 }, (_, index) => (
        <TR key={index} className="hover:bg-transparent">
          {COLUMNS.map((column) => (
            <TD key={column} className="py-2.5 align-middle">
              <div className="h-3 w-full rounded-[2px] bg-surface-3" />
            </TD>
          ))}
        </TR>
      ))}
    </>
  );
}

/**
 * Every value a row paints, resolved once by the parent. Rows are memoised on
 * these primitives plus the raw row, so a render-progress tick that only moves
 * one batch does not reconcile the other rows' DOM.
 */
interface RowView {
  rowKey: string;
  batch: string;
  album: string;
  channel: string;
  role: string | null;
  stage: string;
  stageTone: ProgressTone;
  progressText: string;
  progressPercent: number;
  progressTone: ProgressTone;
  musicPrimary: string;
  musicSecondary: string | null;
  imagePrimary: string;
  imageSecondary: string | null;
  videoPrimary: string | null;
  videoSecondary: string | null;
  mergePrimary: string | null;
  youtubePrimary: string;
  youtubeTone: ProgressTone;
  youtubeUrl: string | null;
  updatedPrimary: string;
  updatedTitle: string | null;
  runDate: string;
}

function buildRowView(
  row: ProgressRow,
  local: LocalVideoSummary,
  manualMode: boolean,
): RowView {
  const music = musicCellText(row);
  const image = imageCellText(row, manualMode);
  const video = localVideoState(row);
  const progress = progressPercent(row);
  const stageDisplay = localStageDisplay(row, local);
  const displayProgress =
    local.total > 0
      ? {
          text: local.percent >= 100 ? "100%" : `${local.percent}%`,
          percent: local.percent,
        }
      : progress;
  const youtube = youtubeCellText(row);
  const backendUpdated = updatedCellText(row);
  const updated =
    local.updatedAt !== null
      ? {
          primary: relativeTime(new Date(local.updatedAt).toISOString()),
          secondary: null,
          title: new Date(local.updatedAt).toLocaleString(),
        }
      : backendUpdated;
  const channel = channelCellText(row);
  const role =
    channel.secondary === "OK"
      ? "Primary"
      : channel.secondary === "ALT"
        ? "Secondary"
        : channel.secondary;
  return {
    rowKey: rowKey(row),
    batch: row.batch || "",
    album: row.album ?? "",
    channel: channel.primary,
    role,
    stage: stageDisplay.text,
    stageTone: stageDisplay.tone,
    progressText: displayProgress.text,
    progressPercent: displayProgress.percent,
    progressTone: statusBadgeTone(row.status),
    musicPrimary: music.primary,
    musicSecondary: music.secondary,
    imagePrimary: image.primary,
    imageSecondary: image.secondary,
    videoPrimary: local.videoPrimary ?? video.converter,
    videoSecondary: local.videoSecondary,
    mergePrimary: local.mergePrimary ?? video.merge,
    youtubePrimary: youtube.primary,
    youtubeTone: youtube.tone,
    youtubeUrl: youtube.url,
    updatedPrimary: updated.primary,
    updatedTitle: updated.title ?? null,
    runDate: runDateLabel(row.run_date),
  };
}

function sameView(left: RowView, right: RowView): boolean {
  if (left === right) return true;
  for (const key of Object.keys(left) as Array<keyof RowView>) {
    if (left[key] !== right[key]) return false;
  }
  return true;
}

interface ProgressRowViewProps {
  row: ProgressRow;
  /** Full row content: the context menu reads fields the table does not show. */
  rowRevision: string;
  view: RowView;
  selected: boolean;
  onSelect: (row: ProgressRow) => void;
  onOpenExternal: (url: string) => void;
  onContextMenu: (event: React.MouseEvent, row: ProgressRow) => void;
  onMenuAt: (x: number, y: number, row: ProgressRow) => void;
}

const ProgressRowView = memo(
  function ProgressRowView({
    row,
    view,
    selected,
    onSelect,
    onOpenExternal,
    onContextMenu,
    onMenuAt,
  }: ProgressRowViewProps) {
    return (
      <TR
        data-testid="progress-row"
        data-row-key={view.rowKey}
        aria-selected={selected}
        tabIndex={0}
        className={classNames(
          "cursor-pointer align-middle focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent",
          selected && "bg-accent-soft hover:bg-accent-soft",
        )}
        onClick={() => onSelect(row)}
        onContextMenu={(event) => onContextMenu(event, row)}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onSelect(row);
          }
          if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
            event.preventDefault();
            const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
            onMenuAt(rect.left + 24, rect.top + 24, row);
          }
        }}
      >
        <TD className="py-2 font-mono text-meta text-text-primary">
          {view.runDate}
          <SubLine>{view.batch || "Not reported"}</SubLine>
        </TD>
        <TD className="py-2">
          <span className="block truncate text-meta text-text-primary">{view.channel}</span>
          {view.role ? <SubLine>{view.role}</SubLine> : null}
        </TD>
        <TD className="py-2">
          <span className="block truncate text-meta text-text-primary" title={view.album}>
            {view.album.trim() || "—"}
          </span>
        </TD>
        <TD className="py-2">
          <Badge tone={view.stageTone}>{view.stage}</Badge>
        </TD>
        <TD className="py-2">
          <div className="flex items-center gap-1.5">
            <div
              className="h-1.5 w-12 overflow-hidden rounded-full bg-surface-3"
              role="progressbar"
              aria-label="Stage progress"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={view.progressPercent}
            >
              <div
                className={classNames(
                  "h-full rounded-full",
                  view.progressPercent >= 100
                    ? "bg-success"
                    : view.progressTone === "danger"
                      ? "bg-danger"
                      : "bg-accent",
                )}
                style={{ width: `${view.progressPercent}%` }}
              />
            </div>
            <span className="text-caption text-text-secondary text-tabular">
              {view.progressText}
            </span>
          </div>
        </TD>
        <TD className="py-2">
          <span className="block truncate text-meta text-text-primary">{view.musicPrimary}</span>
          {view.musicSecondary ? <SubLine>{view.musicSecondary}</SubLine> : null}
        </TD>
        <TD className="py-2">
          <span className="block truncate text-meta text-text-primary">{view.imagePrimary}</span>
          {view.imageSecondary ? <SubLine>{view.imageSecondary}</SubLine> : null}
        </TD>
        <TD className="py-2 text-meta" data-testid="progress-video">
          {view.videoPrimary ? (
            <>
              <span className="block truncate">{view.videoPrimary}</span>
              {view.videoSecondary ? <SubLine>{view.videoSecondary}</SubLine> : null}
            </>
          ) : (
            <span className="block text-text-muted" title={PIPELINE_MISSING}>
              —
            </span>
          )}
        </TD>
        <TD className="py-2 text-meta" data-testid="progress-merge">
          {view.mergePrimary ? (
            <span className="block truncate">{view.mergePrimary}</span>
          ) : (
            <span className="block text-text-muted" title={PIPELINE_MISSING}>
              —
            </span>
          )}
        </TD>
        <TD className="py-2">
          {view.youtubeUrl ? (
            <button
              type="button"
              className="inline-flex max-w-full items-center gap-1 truncate text-meta text-accent hover:text-accent-hover hover:underline"
              title={view.youtubeUrl}
              onClick={(event) => {
                event.stopPropagation();
                onOpenExternal(view.youtubeUrl ?? "");
              }}
            >
              <Icon name="fa-arrow-up-right-from-square" size={12} />
              <span className="truncate">{view.youtubePrimary}</span>
            </button>
          ) : (
            <Badge tone={view.youtubeTone}>{view.youtubePrimary}</Badge>
          )}
        </TD>
        <TD className="py-2 font-mono text-caption text-text-secondary">
          <span className="whitespace-normal" title={view.updatedTitle ?? undefined}>{view.updatedPrimary}</span>
        </TD>
      </TR>
    );
  },
  (prev, next) =>
    prev.selected === next.selected &&
    prev.rowRevision === next.rowRevision &&
    prev.onSelect === next.onSelect &&
    prev.onOpenExternal === next.onOpenExternal &&
    prev.onContextMenu === next.onContextMenu &&
    prev.onMenuAt === next.onMenuAt &&
    sameView(prev.view, next.view),
);

interface RowMenuState {
  x: number;
  y: number;
  row: ProgressRow;
}

function ContextItem({
  children,
  disabled = false,
  onClick,
  title,
}: {
  children: ReactNode;
  disabled?: boolean;
  onClick: () => void;
  title?: string;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      disabled={disabled}
      title={title}
      className="flex h-7 w-full items-center whitespace-nowrap rounded-[5px] px-2 text-left text-body text-text-secondary hover:bg-surface-hover hover:text-text-primary disabled:cursor-not-allowed disabled:opacity-40"
      onClick={onClick}
    >
      {children}
    </button>
  );
}

export function ProgressTable({
  rows,
  loading,
  selectedKey,
  manualMode,
  onSelect,
  onOpenExternal,
  onClearFilters,
  pipeline,
  onOpenFolder,
  onReveal,
  onCopy,
  onRetryImage,
  onPipelineCancel,
  onPipelineClear,
  onPipelineMerge,
  onPipelineRetry,
  onPipelineStart,
  onPipelineForce,
  onRetryDrafts,
  onRetrySuno,
  onDownloadMissing,
  onChangeRunFolder,
  onUpload,
  onDeleteBatch,
  manualFolderFor,
}: ProgressTableProps) {
  const [menu, setMenu] = useState<RowMenuState | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const hasUnreportedVideo = rows.some((row) => localVideoState(row).source === "none");

  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    // Scrolling inside the menu must not close it: a run with many tracks has
    // more actions than fit on a small window.
    const onScroll = (event: Event) => {
      if (event.target instanceof Node && menuRef.current?.contains(event.target)) return;
      close();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    window.addEventListener("click", close);
    window.addEventListener("contextmenu", close);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("contextmenu", close);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("keydown", onKey);
    };
  }, [menu]);

  // Keep the whole menu on screen whatever its real height is.
  useLayoutEffect(() => {
    const element = menuRef.current;
    if (!menu || !element) return;
    const top = Math.max(8, Math.min(menu.y, window.innerHeight - element.offsetHeight - 8));
    const left = Math.max(8, Math.min(menu.x, window.innerWidth - element.offsetWidth - 8));
    element.style.top = `${top}px`;
    element.style.left = `${left}px`;
  }, [menu]);

  const openMenu = useCallback(
    (event: React.MouseEvent, row: ProgressRow) => {
      event.preventDefault();
      event.stopPropagation();
      onSelect(row);
      setMenu({
        x: Math.min(event.clientX, Math.max(8, window.innerWidth - 316)),
        y: Math.max(
          8,
          Math.min(event.clientY, window.innerHeight - Math.min(560, window.innerHeight - 16)),
        ),
        row,
      });
    },
    [onSelect],
  );

  const openMenuAt = useCallback((x: number, y: number, row: ProgressRow) => {
    setMenu({ x, y, row });
  }, []);

  const run = (action: () => void) => {
    setMenu(null);
    action();
  };

  const runDir = menu?.row.meta.run_dir?.trim() ?? "";
  const youtubeUrl = menu?.row.meta.youtube_url?.trim() ?? "";
  const rowAlbum = menu?.row.album?.trim() ?? "";
  const canRetryImages = Boolean(menu && onRetryImage);
  const menuLocal = menu ? localVideoForRow(menu.row, pipeline) : null;
  const longJobs = menuLocal?.jobs.filter((job) => job.branch === "long") ?? [];
  const reelJobs = menuLocal?.jobs.filter((job) => job.branch === "reel") ?? [];
  const mergeJobs = longJobs.length > 0 ? longJobs : reelJobs;
  const mergeBranchLabel = longJobs.length > 0 ? "long 16:9" : "reel 9:16";
  const mergeJob = mergeJobs[0] ?? null;
  const mergeBatchId = mergeJob
    ? (pipeline?.jobs.find((job) => job.id === mergeJob.id)?.batchId ?? null)
    : null;
  const mergeRunning = mergeJobs.some(
    (job) => job.status === "rendering" || job.status === "encoding" || job.status === "queued",
  );
  const mergeFailedJobs = mergeJobs.some(
    (job) => job.status === "failed" || job.status === "cancelled",
  );
  const mergeDone = mergeJobs.length > 0 && mergeJobs.every((job) => job.status === "done");
  const mergeReady = Boolean(mergeBatchId && mergeDone && !mergeFailedJobs && !mergeRunning);
  const canMerge = Boolean(mergeBatchId && mergeReady && onPipelineMerge);
  const mergeHint = !menuLocal || menuLocal.total === 0
    ? "No local render queue for this run."
    : mergeJobs.length === 0
      ? "No videos are ready to merge."
      : mergeFailedJobs
        ? `Retry the failed ${mergeBranchLabel} renders before merging.`
        : mergeRunning
          ? `Wait for the running ${mergeBranchLabel} render to finish.`
          : !mergeDone
            ? `All ${mergeBranchLabel} tracks must finish rendering before merging.`
            : undefined;
  const rowForceJobIds = menuLocal?.jobs.map((job) => job.id) ?? [];
  const draftFailures = menu?.row.meta.draft_failed_song_ids ?? [];
  const sunoFailures = menu?.row.meta.suno_failed_song_ids ?? [];
  const manualFolder = menu && manualFolderFor ? manualFolderFor(menu.row) : null;
  const expected = menu?.row.meta.expected ?? 0;
  const saved = menu?.row.meta.saved ?? menu?.row.meta.download_ready ?? 0;
  const missingMp3s = Math.max(0, expected - saved);

  return (
    <>
    <Card className="overflow-hidden" data-testid="progress-table-card">
      <div className="flex items-start justify-between gap-4 border-b border-border px-4 py-3">
        <div>
          <h2 className="text-title font-semibold text-text-primary">Operational rows</h2>
          <p className="mt-0.5 text-meta text-text-secondary">
            Select a row for its stage timeline, paths and recovery actions. Right-click a row for
            run-folder, copy and upload actions.
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="font-mono text-caption text-text-muted">
            {loading ? "Loading" : null}
          </span>
          {onPipelineClear &&
          pipeline &&
          !pipeline.running &&
          pipeline.jobs.some((job) => job.status === "done" || job.status === "cancelled") ? (
            <Button
              variant="ghost"
              className="h-7 px-2"
              onClick={onPipelineClear}
              data-testid="pipeline-clear"
            >
              Clear finished
            </Button>
          ) : null}
        </div>
      </div>

      <div className="max-h-[560px] overflow-auto">
        <table className="w-full min-w-[952px] table-fixed border-collapse text-body">
          <colgroup>
            <col className="w-[86px]" />
            <col className="w-[104px]" />
            <col className="w-[128px]" />
            <col className="w-[76px]" />
            <col className="w-[80px]" />
            <col className="w-[76px]" />
            <col className="w-[104px]" />
            <col className="w-[88px]" />
            <col className="w-[62px]" />
            <col className="w-[76px]" />
            <col className="w-[72px]" />
          </colgroup>
          <THead className="sticky top-0 z-10">
            <TR className="hover:bg-transparent">
              {COLUMNS.map((column) => (
                <TH key={column} className="bg-surface-2">
                  {column}
                </TH>
              ))}
            </TR>
          </THead>
          <TBody>
            {loading && rows.length === 0 ? <SkeletonRows /> : null}

            {!loading && rows.length === 0 ? (
              <TR className="hover:bg-transparent">
                <TD colSpan={COLUMNS.length} className="py-10 text-center">
                  <p className="text-body text-text-secondary">No runs match these filters.</p>
                  <Button className="mt-3" variant="secondary" onClick={onClearFilters}>
                    Clear filters
                  </Button>
                </TD>
              </TR>
            ) : null}

            {rows.map((row) => {
              const key = rowKey(row);
              return (
                <ProgressRowView
                  key={key}
                  row={row}
                  rowRevision={JSON.stringify(row)}
                  view={buildRowView(row, localVideoForRow(row, pipeline), manualMode)}
                  selected={key === selectedKey}
                  onSelect={onSelect}
                  onOpenExternal={onOpenExternal}
                  onContextMenu={openMenu}
                  onMenuAt={openMenuAt}
                />
              );
            })}
          </TBody>
        </table>
      </div>

      {!loading && rows.length > 0 && hasUnreportedVideo ? (
        <p className="border-t border-border px-4 py-2 text-caption text-text-muted">{PIPELINE_MISSING}.</p>
      ) : null}
    </Card>

    {menu
      ? createPortal(
          <div
            ref={menuRef}
            role="menu"
            aria-label="Progress row actions"
            className="fixed z-[100] max-h-[calc(100vh-16px)] w-[300px] overflow-y-auto rounded-card border border-border bg-surface-1 p-1 shadow-[0_18px_48px_rgba(0,0,0,.55)]"
            style={{ left: menu.x, top: menu.y }}
            onClick={(event) => event.stopPropagation()}
            data-testid="progress-row-menu"
          >
            <ContextItem
              disabled={!runDir}
              onClick={() => run(() => onOpenFolder?.(runDir))}
            >
              <Icon name="fa-folder-open" size={11} className="mr-2" />
              Open run folder
            </ContextItem>
            <ContextItem
              disabled={!runDir}
              onClick={() => run(() => onDownloadMissing?.(menu.row))}
            >
              <Icon name="fa-download" size={11} className="mr-2" />
              Download missing MP3s{missingMp3s > 0 ? ` (${missingMp3s})` : ""}
            </ContextItem>
            <ContextItem
              disabled={!runDir}
              onClick={() => run(() => onChangeRunFolder?.(menu.row))}
            >
              <Icon name="fa-folder-tree" size={11} className="mr-2" />
              Change run folder & resume…
            </ContextItem>
            <ContextItem
              disabled={!menuLocal?.mergedPath && !menuLocal?.outputPath}
              onClick={() =>
                run(() => onReveal?.(menuLocal?.mergedPath ?? menuLocal?.outputPath ?? ""))
              }
            >
              <Icon name="fa-film" size={11} className="mr-2" />
              Reveal rendered video
            </ContextItem>
            <ContextItem
              disabled={!menu.row.meta.batch_id}
              onClick={() => run(() => onCopy?.(menu.row.meta.batch_id))}
            >
              <Icon name="fa-copy" size={11} className="mr-2" />
              Copy batch ID
            </ContextItem>
            <ContextItem disabled={!rowAlbum} onClick={() => run(() => onCopy?.(rowAlbum))}>
              <Icon name="fa-copy" size={11} className="mr-2" />
              Copy album
            </ContextItem>
            {draftFailures.length > 0 ? (
              <ContextItem onClick={() => run(() => onRetryDrafts?.(menu.row))}>
                <Icon name="fa-rotate-right" size={11} className="mr-2" />
                Retry failed drafts ({draftFailures.length})
              </ContextItem>
            ) : null}
            {sunoFailures.length > 0 ? (
              <ContextItem onClick={() => run(() => onRetrySuno?.(menu.row))}>
                <Icon name="fa-rotate-right" size={11} className="mr-2" />
                Retry failed Suno ({sunoFailures.length})
              </ContextItem>
            ) : null}
            {manualFolder ? (
              <ContextItem onClick={() => run(() => onOpenFolder?.(manualFolder))}>
                <Icon name="fa-folder-open" size={11} className="mr-2" />
                Open manual folder
              </ContextItem>
            ) : null}
            <div className="my-1 h-px bg-border" />
            <ContextItem
              disabled={!canRetryImages}
              onClick={() => run(() => onRetryImage?.(menu.row))}
            >
              <Icon name="fa-rotate-right" size={11} className="mr-2" />
              Retry images
            </ContextItem>
            <ContextItem
              disabled={!menuLocal?.running || !onPipelineCancel}
              onClick={() => run(() => onPipelineCancel?.(rowForceJobIds))}
            >
              <Icon name="fa-stop" size={11} className="mr-2" />
              Cancel video render
            </ContextItem>
            <ContextItem
              disabled={!onPipelineStart}
              onClick={() =>
                run(() => {
                  // A cancelled render is no longer queued, so "start" alone
                  // could never continue it.
                  if (menuLocal && (menuLocal.cancelled > 0 || menuLocal.failed > 0)) {
                    onPipelineForce?.({ mode: "repair", jobIds: rowForceJobIds });
                  } else {
                    onPipelineStart?.();
                  }
                })
              }
            >
              <Icon name="fa-play" size={11} className="mr-2" />
              Continue video render
            </ContextItem>
            <ContextItem
              disabled={!menuLocal?.retryBatchId || !onPipelineRetry}
              onClick={() => run(() => onPipelineRetry?.(menuLocal?.retryBatchId ?? ""))}
            >
              <Icon name="fa-rotate-right" size={11} className="mr-2" />
              Retry failed render
            </ContextItem>
            <ContextItem
              disabled={!canMerge}
              title={mergeHint}
              onClick={() =>
                run(() => onPipelineMerge?.(mergeBatchId ?? ""))
              }
            >
              <Icon name="fa-object-group" size={11} className="mr-2" />
              {menuLocal?.mergedPath ? "Merge videos again" : "Merge videos"}
            </ContextItem>
            <ContextItem
              disabled={!onPipelineForce || !menu.row.meta.batch_id || !menu.row.meta.profile_id}
              onClick={() =>
                run(() =>
                  onPipelineForce?.({
                    mode: "force",
                    jobIds: rowForceJobIds,
                    row: {
                      batchId: menu.row.meta.batch_id ?? "",
                      profileId: menu.row.meta.profile_id ?? "",
                      role: menu.row.meta.role || "OK",
                    },
                  }),
                )
              }
            >
              <Icon name="fa-rotate-right" size={11} className="mr-2" />
              Force regenerate MP4s
            </ContextItem>
            <ContextItem
              disabled={!menuLocal || menuLocal.total === 0 || !onPipelineForce}
              onClick={() =>
                run(() =>
                  onPipelineForce?.({
                    mode: "repair",
                    jobIds: rowForceJobIds,
                  }),
                )
              }
            >
              <Icon name="fa-wrench" size={11} className="mr-2" />
              Repair missing/broken MP4s
            </ContextItem>
            {menuLocal?.jobs.slice(0, 8).map((job) => (
              <ContextItem
                key={job.id}
                title={job.title}
                onClick={() => run(() => onPipelineForce?.({ mode: "single", jobIds: [job.id] }))}
              >
                <Icon name="fa-film" size={11} className="mr-2" />
                <span className="min-w-0 flex-1 truncate">
                  Regenerate {job.title || "track"}
                </span>
              </ContextItem>
            ))}
            <ContextItem
              disabled={!youtubeUrl}
              onClick={() => run(() => onOpenExternal(youtubeUrl))}
            >
              <Icon name="fa-arrow-up-right-from-square" size={11} className="mr-2" />
              Open YouTube URL
            </ContextItem>
            <ContextItem disabled={!onUpload} onClick={() => run(() => onUpload?.(menu.row))}>
              <Icon name="fa-arrow-up-from-bracket" size={11} className="mr-2" />
              Upload to YouTube…
            </ContextItem>
            <div className="my-1 h-px bg-border" />
            <ContextItem
              disabled={!onDeleteBatch}
              onClick={() => run(() => onDeleteBatch?.(menu.row))}
            >
              <Icon name="fa-trash" size={11} className="mr-2" />
              Delete batch…
            </ContextItem>
          </div>,
          document.body,
        )
      : null}
    </>
  );
}

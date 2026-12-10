"""Progress page — Create studio chrome with operational pipeline information architecture."""

from __future__ import annotations

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from features.create.widgets.create_header import CreateHeader
from features.create.widgets.icons import apply_button_icon, icon_label
from features.create.widgets.studio_controls import StudioCheckBox, StudioComboBox, StudioDateEdit
from features.create.widgets.studio_panel import NestedPanel, fill_studio_canvas, paint_studio_card
from features.progress.progress_styles import build_progress_page_qss
from features.progress.widgets.error_banner import ProgressErrorBanner, ProgressWarningBanner
from features.progress.widgets.operational_rows_card import EffectiveProgressRow, OperationalRowsCard
from features.progress.widgets.progress_detail_card import ProgressDetailCard
from features.progress.widgets.stats_row import ProgressStatsRow
from shared.lib.formatting import today_ymd
from shared.lib.manual_asset_paths import ManualAssetInspection, manual_inspection_key, normalize_image_source_mode
from shared.lib.ui_font import ensure_inter_loaded, studio_font
from shared.lib.video_runtime_inspection import (
    ProgressRuntimePresentation,
    progress_runtime_key,
    row_is_idle_progress_row,
)
from shared.models.auth import ProfileResponse
from shared.models.platform import (
    ProgressFilters,
    ProgressRow,
    UserSettingsResponse,
)
from shared.services.file_service import ensure_directory, open_path
from shared.services.platform_api import PlatformApi
from shared.services.video_pipeline_coordinator import get_video_pipeline_coordinator
from shared.services.video_workspace_service import get_video_workspace_service
from shared.services.workspace_cache import WorkspaceCache
from shared.widgets.pollable_page import PollablePageMixin
from shared.workers.data_workers import (
    YouTubeDirectUploadWorker,
    BatchRetryDraftsWorker,
    BatchRetrySunoWorker,
    ImageRetryJobsWorker,
    ManualInspectionWorker,
    MissingMp3DownloadResult,
    MissingMp3DownloadWorker,
    PublishUploadWorker,
    RunFolderRecoveryResult,
    RunFolderRecoveryWorker,
    SettingsWorker,
    SyncManualImageWorker,
    WorkflowLoadResult,
    WorkflowLoadWorker,
)

DEFAULT_POLL_MS = 45_000
ACTIVE_POLL_MS = 15_000

HELPER_TEXT = (
    "Operational pipeline view for monitoring failures, waiting rows, and recovery actions."
)
SUMMARY_SUFFIX = (
    "Desktop MP3 downloading, converter truth, and merger truth now read the real "
    "desktop runtime when local outputs exist."
)
def _same_local_path(left: str, right: str) -> bool:
    import os

    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


MANUAL_MODE_TEXT = (
    "Manual image mode is active. This page is the recovery handoff for missing "
    "`background-16x9`, `background-9x16`, `thumbnail-16x9`, and `thumbnail-9x16` "
    "assets before video work continues."
)

STAGE_OPTIONS = (
    ("All stages", "all"),
    ("Music", "music"),
    ("Image", "image"),
    ("Export", "export"),
    ("Merge", "merge"),
    ("YouTube", "youtube"),
    ("Completed", "completed"),
    ("Done", "done"),
    ("Error", "error"),
)

PAGE_GAP = 10
_TERMINAL_ACTIVE_HIDE = frozenset({"done", "completed"})


class _FramedHeader(CreateHeader):
    def paintEvent(self, event) -> None:  # noqa: N802
        paint_studio_card(self)


def _hide_from_active_only(entry: EffectiveProgressRow) -> bool:
    """Hide finished desktop pipelines. YouTube and Error stay visible."""
    stage = str(entry.effective_stage or "").strip().lower()
    if stage in _TERMINAL_ACTIVE_HIDE:
        return True
    return row_is_idle_progress_row(
        entry.row,
        merge=entry.effective_merge,
        stage=entry.effective_stage,
        status=entry.effective_status,
    )


def _display_limit_from_text(raw: str, *, default: int = 10) -> int:
    try:
        return max(1, int(str(raw or "").strip() or default))
    except ValueError:
        return default


def _api_fetch_limit(display_limit: int, *, active_only: bool = False, stage: str = "all") -> int:
    """Over-fetch so client-side Active/Stage filters can still fill the display limit.

    Stage can change without a refetch, so the Progress page always loads a wider
    window than the UI Limit (capped at 100).
    """
    _ = active_only, stage
    resolved = max(1, int(display_limit))
    return min(100, max(resolved * 5, 50))


def _matches_stage_filter(effective_stage: str, stage_filter: str) -> bool:
    normalized = str(effective_stage or "").strip().lower()
    aliases = {
        "export": {"export", "converter"},
        "merge": {"merge", "merger"},
    }
    allowed = aliases.get(stage_filter, {stage_filter})
    return normalized in allowed


def filter_effective_progress_rows(
    entries: list[EffectiveProgressRow],
    *,
    active_only: bool,
    stage: str,
    limit: int | None,
) -> list[EffectiveProgressRow]:
    """Apply Active → Stage → Limit on post-overlay effective stages."""
    filtered = list(entries)
    if active_only:
        filtered = [entry for entry in filtered if not _hide_from_active_only(entry)]
    stage_key = str(stage or "all").strip().lower() or "all"
    if stage_key != "all":
        filtered = [
            entry
            for entry in filtered
            if _matches_stage_filter(entry.effective_stage, stage_key)
        ]
    if limit is not None:
        return filtered[: max(1, int(limit))]
    return filtered


class ProgressView(PollablePageMixin, QScrollArea):
    """Operational progress table with filters, runtime overlay, and recovery actions."""

    poll_interval_ms = DEFAULT_POLL_MS

    def __init__(
        self,
        api: PlatformApi,
        parent: QWidget | None = None,
        *,
        cache: WorkspaceCache | None = None,
    ) -> None:
        QScrollArea.__init__(self, parent)
        self._init_pollable()
        self._api = api
        self._publish_upload_worker: PublishUploadWorker | None = None
        self._cache = cache or WorkspaceCache()
        self._worker: WorkflowLoadWorker | None = None
        self._settings_worker: SettingsWorker | None = None
        self._inspection_worker: ManualInspectionWorker | None = None
        self._sync_worker: SyncManualImageWorker | None = None
        self._image_retry_worker: ImageRetryJobsWorker | None = None
        self._draft_retry_worker: BatchRetryDraftsWorker | None = None
        self._suno_retry_worker: BatchRetrySunoWorker | None = None
        self._run_folder_recovery_worker: RunFolderRecoveryWorker | None = None
        self._missing_mp3_worker: MissingMp3DownloadWorker | None = None
        # Auto missing-MP3 recovery: the account-wide pending download sync only
        # sees tracks the *server* marks undownloaded, so a file missing on this
        # PC is never re-fetched on its own. Reuse the manual right-click path,
        # one channel per cycle, with a per-channel cooldown.
        self._auto_missing_mp3_interval_ms = 60_000
        self._auto_missing_mp3_cooldown_s = 600.0
        self._auto_missing_mp3_attempted: dict[tuple[str, str, str], float] = {}
        self._auto_missing_mp3_timer = QTimer(self)
        self._auto_missing_mp3_timer.setInterval(self._auto_missing_mp3_interval_ms)
        self._auto_missing_mp3_timer.timeout.connect(self._maybe_auto_download_missing_mp3s)
        self._auto_missing_mp3_timer.start()
        # Uploads started by the pipeline have no server row until the file has
        # landed, so repaint while any slot reports live activity.
        self._upload_activity_timer = QTimer(self)
        self._upload_activity_timer.setInterval(1_000)
        self._upload_activity_timer.timeout.connect(self._tick_upload_activity)
        self._upload_activity_timer.start()
        self._pending_auto_continue_key: tuple[str, str, str] | None = None
        self._rows: list[ProgressRow] = []
        self._runtime_by_key: dict[str, ProgressRuntimePresentation] = {}
        self._video_inspections: dict = {}
        self._manual_inspections: dict[str, ManualAssetInspection] = {}
        self._image_source_mode = "ai"
        self._loading = True
        self._is_error = False
        self._ever_loaded = False
        self._syncing_batch_id = ""
        self._progress_load_error = ""
        self._selected_entry: EffectiveProgressRow | None = None
        self._pending_continue: object | None = None
        self.setObjectName("progress_workspace")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ensure_inter_loaded()
        self.setStyleSheet(build_progress_page_qss())
        self.setFont(studio_font(12))
        fill_studio_canvas(self.viewport())

        container = QWidget()
        container.setObjectName("progress_workspace")
        container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        fill_studio_canvas(container)
        root = QVBoxLayout(container)
        root.setContentsMargins(PAGE_GAP, PAGE_GAP, 0, PAGE_GAP)
        root.setSpacing(PAGE_GAP)

        self._refresh_btn = QPushButton("Refresh")
        self._refresh_btn.setObjectName("SecondaryButton")
        self._refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_btn.setFixedHeight(28)
        apply_button_icon(self._refresh_btn, "refresh-cw")
        self._refresh_btn.clicked.connect(self.refresh_data)
        trailing = QWidget()
        trailing_row = QHBoxLayout(trailing)
        trailing_row.setContentsMargins(0, 0, 0, 0)
        trailing_row.setSpacing(8)
        trailing_row.addWidget(self._refresh_btn)
        header = _FramedHeader(
            title="Progress",
            subtitle="Operational scan of active runs, failures, and recovery actions.",
            meta="",
            eyebrow="WORKSPACE",
            trailing=trailing,
        )
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        root.addWidget(header)

        helper = QLabel(HELPER_TEXT)
        helper.setObjectName("PageSubtitle")
        helper.setWordWrap(True)
        helper.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        root.addWidget(helper)

        self._summary_label = QLabel("Loading progress rows...")
        self._summary_label.setObjectName("PageSubtitle")
        self._summary_label.setWordWrap(True)
        root.addWidget(self._summary_label)

        self._manual_banner = NestedPanel()
        manual_layout = QHBoxLayout(self._manual_banner)
        manual_layout.setContentsMargins(12, 10, 12, 10)
        manual_layout.setSpacing(8)
        manual_layout.addWidget(icon_label("image", size=16), 0, Qt.AlignmentFlag.AlignTop)
        manual_copy = QLabel(MANUAL_MODE_TEXT)
        manual_copy.setObjectName("PageSubtitle")
        manual_copy.setWordWrap(True)
        manual_layout.addWidget(manual_copy, 1)
        self._manual_banner.hide()
        root.addWidget(self._manual_banner)

        self._stats_row = ProgressStatsRow()
        root.addWidget(self._stats_row, 0)

        self._meta_label = QLabel("")
        self._meta_label.setObjectName("FieldLabel")
        self._meta_label.setWordWrap(True)
        root.addWidget(self._meta_label)

        self._warning_banner = ProgressWarningBanner()
        self._export_validation_label = self._warning_banner._label
        self._warning_banner.hide()
        root.addWidget(self._warning_banner, 0)

        self._error_banner = ProgressErrorBanner()
        self._error_banner.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._error_banner.retry_requested.connect(self.refresh_data)
        self._error_banner.hide()
        root.addWidget(self._error_banner, 0)

        self._filter_strip = self._build_filter_strip()
        root.addWidget(self._filter_strip, 0)

        self._rows_card = OperationalRowsCard()
        self._rows_card.open_folder_requested.connect(self._open_manual_folder)
        self._rows_card.open_run_folder_requested.connect(self._open_manual_folder)
        self._rows_card.sync_manual_requested.connect(self._sync_manual_assets)
        self._rows_card.retry_images_requested.connect(self._retry_images)
        self._rows_card.enqueue_images_requested.connect(self._enqueue_images)
        self._rows_card.retry_drafts_requested.connect(self._retry_failed_drafts)
        self._rows_card.retry_suno_requested.connect(self._retry_failed_suno)
        self._rows_card.upload_youtube_requested.connect(self._upload_row_to_youtube)
        self._rows_card.upload_youtube_with_playlist_requested.connect(
            self._upload_row_to_youtube_with_playlist
        )
        self._rows_card.cancel_publish_upload_requested.connect(self._cancel_publish_upload)
        self._rows_card.force_export_regenerate_requested.connect(
            lambda row: self._run_video_pipeline_action(row, "force_export")
        )
        self._rows_card.rebuild_export_requested.connect(
            lambda row: self._run_video_pipeline_action(row, "repair_export")
        )
        self._rows_card.repair_export_requested.connect(
            lambda row: self._run_video_pipeline_action(row, "repair_export")
        )
        self._rows_card.regenerate_track_requested.connect(
            lambda row, mp3_path: self._run_video_pipeline_action(
                row, "force_export", mp3_paths=[mp3_path]
            )
        )
        self._rows_card.start_export_requested.connect(
            lambda row: self._run_video_pipeline_action(row, "repair_export")
        )
        self._rows_card.start_merge_requested.connect(
            lambda row: self._run_video_pipeline_action(row, "merge")
        )
        self._rows_card.cancel_job_requested.connect(self._cancel_active_video_job)
        self._rows_card.stop_exporting_requested.connect(self._stop_exporting)
        self._rows_card.continue_progress_requested.connect(self._continue_progress)
        self._rows_card.change_run_folder_requested.connect(self._change_run_folder)
        self._rows_card.download_missing_mp3s_requested.connect(self._download_missing_mp3s)
        self._rows_card.row_selected.connect(self._on_row_selected)

        self._detail_card = ProgressDetailCard()
        self._detail_card.open_folder_requested.connect(self._open_manual_folder)
        self._detail_card.open_run_folder_requested.connect(self._open_manual_folder)
        self._detail_card.sync_manual_requested.connect(self._sync_manual_assets)
        self._detail_card.view_history_requested.connect(self._on_view_history_requested)

        self._rows_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._rows_splitter.setChildrenCollapsible(False)
        self._rows_splitter.setHandleWidth(6)
        self._rows_splitter.addWidget(self._rows_card)
        self._rows_splitter.addWidget(self._detail_card)
        self._detail_card.setMinimumWidth(380)
        self._detail_card.setMaximumWidth(500)
        self._rows_splitter.setStretchFactor(0, 1)
        self._rows_splitter.setStretchFactor(1, 0)
        self._rows_splitter.setSizes([1000, 400])
        self._rows_splitter.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        root.addWidget(self._rows_splitter, 1)

        self._from_date.dateChanged.connect(lambda *_: self._on_filters_changed())
        self._to_date.dateChanged.connect(lambda *_: self._on_filters_changed())
        self._active_only.stateChanged.connect(lambda *_: self._on_filters_changed())
        self._limit.currentTextChanged.connect(lambda *_: self._on_filters_changed())
        self._stage_filter.currentTextChanged.connect(lambda *_: self._render())

        self.setWidget(container)
        self._container = container
        self._enter_loading_state()

    def _build_filter_strip(self) -> QWidget:
        strip = NestedPanel()
        strip.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        row = QHBoxLayout(strip)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(8)
        today = QDate.fromString(today_ymd(), "yyyy-MM-dd")
        from_label = QLabel("From")
        from_label.setObjectName("FieldLabel")
        to_label = QLabel("To")
        to_label.setObjectName("FieldLabel")
        filter_icon = icon_label("filter", size=14)
        self._from_date = StudioDateEdit()
        self._from_date.setDate(today)
        self._from_date.setFixedWidth(132)
        self._to_date = StudioDateEdit()
        self._to_date.setDate(today)
        self._to_date.setFixedWidth(132)
        self._active_only = StudioCheckBox("Active only")
        limit_label = QLabel("Limit")
        limit_label.setObjectName("FieldLabel")
        self._limit = StudioComboBox()
        self._limit.addItems(["10", "25", "50", "100"])
        self._limit.setCurrentText("10")
        self._limit.setFixedWidth(72)
        stage_label = QLabel("Stage")
        stage_label.setObjectName("FieldLabel")
        self._stage_filter = StudioComboBox()
        for label, _value in STAGE_OPTIONS:
            self._stage_filter.addItem(label)
        self._stage_filter.setFixedWidth(120)
        self._filter_refresh_btn = QPushButton("Refresh")
        self._filter_refresh_btn.setObjectName("SecondaryButton")
        self._filter_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._filter_refresh_btn.setFixedHeight(28)
        apply_button_icon(self._filter_refresh_btn, "refresh-cw")
        self._filter_refresh_btn.clicked.connect(self.refresh_data)
        row.addWidget(filter_icon)
        row.addWidget(from_label)
        row.addWidget(self._from_date)
        row.addWidget(to_label)
        row.addWidget(self._to_date)
        row.addWidget(self._active_only)
        row.addWidget(limit_label)
        row.addWidget(self._limit)
        row.addWidget(stage_label)
        row.addWidget(self._stage_filter)
        row.addWidget(self._filter_refresh_btn)
        row.addStretch()
        return strip

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_container"):
            self._container.setMinimumHeight(max(self.viewport().height(), 480))

    def activate_page(self) -> None:
        self._refresh_settings()
        PollablePageMixin.activate_page(self)

    def deactivate_page(self) -> None:
        PollablePageMixin.deactivate_page(self)

    def _on_filters_changed(self) -> None:
        interval = ACTIVE_POLL_MS if self._active_only.isChecked() else DEFAULT_POLL_MS
        self._poll_timer.setInterval(interval)
        self.refresh_data()

    def _display_limit(self) -> int:
        return _display_limit_from_text(self._limit.currentText(), default=10)

    def _current_filters(self) -> ProgressFilters:
        display_limit = self._display_limit()
        stage = self._current_stage_filter()
        active_only = self._active_only.isChecked()
        # Fetch wider than the UI Limit so Active/Stage can still fill N rows after
        # desktop overlays. Apply Active only on the client (post-overlay truth).
        return ProgressFilters(
            limit=_api_fetch_limit(display_limit, active_only=active_only, stage=stage),
            active_only=False,
            from_date=self._from_date.date().toString("yyyy-MM-dd"),
            to_date=self._to_date.date().toString("yyyy-MM-dd"),
        )

    def _current_stage_filter(self) -> str:
        label = self._stage_filter.currentText()
        for option_label, value in STAGE_OPTIONS:
            if option_label == label:
                return value
        return "all"

    def refresh_data(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if not self._ever_loaded:
            self._loading = True
            self._rows_card.show_loading()
        self._set_refresh_busy(True)
        worker = WorkflowLoadWorker(self._api, self._current_filters(), self)
        worker.succeeded.connect(self._on_loaded)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _on_worker_finished(self) -> None:
        self._worker = None
        self._set_refresh_busy(False)

    def _set_refresh_busy(self, busy: bool) -> None:
        label = "Refreshing…" if busy else "Refresh"
        for button in (self._refresh_btn, self._filter_refresh_btn):
            button.setEnabled(not busy)
            button.setText(label)

    def _refresh_settings(self) -> None:
        if self._settings_worker is not None and self._settings_worker.isRunning():
            return
        worker = SettingsWorker(self._api, self)
        worker.succeeded.connect(self._on_settings_loaded)
        worker.finished.connect(lambda: setattr(self, "_settings_worker", None))
        self._settings_worker = worker
        worker.start()

    def _on_settings_loaded(self, payload: object) -> None:
        if not isinstance(payload, UserSettingsResponse):
            return
        self._image_source_mode = normalize_image_source_mode(payload.image_source_mode)
        manual_mode = self._image_source_mode == "manual"
        self._manual_banner.setVisible(manual_mode)
        self._rows_card.set_manual_mode(manual_mode)
        self._detail_card.set_manual_mode(manual_mode)
        if manual_mode and self._rows:
            self._refresh_manual_inspections()
        else:
            self._manual_inspections = {}
            self._rows_card.set_manual_inspections({})
            self._detail_card.set_manual_inspections({})
        self._render_table()

    def _refresh_manual_inspections(self) -> None:
        if self._image_source_mode != "manual" or not self._rows:
            self._manual_inspections = {}
            self._rows_card.set_manual_inspections({})
            self._detail_card.set_manual_inspections({})
            self._render_table()
            return
        if self._inspection_worker is not None and self._inspection_worker.isRunning():
            return
        worker = ManualInspectionWorker(self._rows, self)
        worker.succeeded.connect(self._on_manual_inspections_loaded)
        worker.finished.connect(lambda: setattr(self, "_inspection_worker", None))
        self._inspection_worker = worker
        worker.start()

    def _on_manual_inspections_loaded(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        self._manual_inspections = payload
        self._rows_card.set_manual_inspections(payload)
        self._detail_card.set_manual_inspections(payload)
        self._update_stats()
        self._render_table()

    def _on_row_selected(self, entry: object) -> None:
        if isinstance(entry, EffectiveProgressRow):
            self._selected_entry = entry
            self._detail_card.set_entry(entry)
        else:
            self._selected_entry = None
            self._detail_card.set_entry(None)
        self._update_export_validation()
        self._announce_selected_row_progress()

    def _announce_selected_row_progress(self) -> None:
        """Mirror the selected row's delivery state in the footer."""
        entry = self._selected_entry
        if entry is None:
            return
        from shared.services.shell_status import emit_shell_status

        row = entry.row
        channel = str(getattr(row, "channel", "") or "").strip()
        album = str(getattr(row, "album", "") or "").strip()
        who = " · ".join(part for part in (channel, album) if part) or str(row.batch)
        delivery = self._rows_card._format_youtube_cell(row)
        if delivery and delivery != "Not started":
            text = f"{who} — YouTube: {delivery}"
        else:
            text = f"{who} — Stage: {str(entry.effective_stage or row.stage or '').strip()}"
        emit_shell_status(text, tone="neutral")

    def _enter_loading_state(self) -> None:
        self._loading = True
        self._is_error = False
        self._error_banner.hide()
        self._summary_label.setText("Loading progress rows...")
        self._rows_card.show_loading()
        self._stats_row.set_summary_counts(active=0, converter=0, waiting=0, failed=0)
        self._update_meta_label(0)

    def _on_failed(self, message: str) -> None:
        self._loading = False
        self._is_error = True
        self._progress_load_error = str(message or "").strip()
        from shared.services.action_feedback import notify_action

        self._error_banner.hide()
        notify_action(
            self._progress_load_error or "Could not load progress rows.", tone="error"
        )
        if self._rows:
            self._render()
            return
        self._rows = []
        self._runtime_by_key = {}
        self._video_inspections = {}
        self._manual_inspections = {}
        self._summary_label.setText(f"Unable to load progress rows. {message}")
        self._rows_card.show_empty()
        self._stats_row.set_summary_counts(active=0, converter=0, waiting=0, failed=0)
        self._update_meta_label(0)

    def _on_loaded(self, payload: object) -> None:
        if not isinstance(payload, WorkflowLoadResult):
            return
        self._loading = False
        self._is_error = False
        self._progress_load_error = ""
        self._ever_loaded = True
        self._error_banner.hide()
        self._rows = payload.response.rows
        self._runtime_by_key = payload.runtime_by_key
        self._video_inspections = dict(getattr(payload, "inspections", None) or {})
        self._rows_card.set_video_inspections(self._video_inspections)
        self._summary_label.setText(f"{payload.response.summary} {SUMMARY_SUFFIX}")
        self._render()
        self._refresh_manual_inspections()
        self._flush_pending_auto_continue()

    def _flush_pending_auto_continue(self) -> None:
        """After a "Change Run Folder & Resume" refresh, run Continue Progress once.

        Same single-step resolver a manual right-click uses — never chains beyond
        one step, so drafts/Suno/export/merge still each need their own trigger
        (or their own automation) exactly as if the user had clicked Continue.
        """
        pending = self._pending_auto_continue_key
        if pending is None:
            return
        self._pending_auto_continue_key = None
        batch_id, profile_id, role = pending
        for entry in self._effective_rows():
            meta = entry.row.meta
            if (
                str(meta.batch_id or "").strip() == batch_id
                and str(meta.profile_id or "").strip() == profile_id
                and str(meta.role or "").strip().upper() == role
            ):
                self._continue_progress(entry)
                return

    def _effective_rows(self) -> list[EffectiveProgressRow]:
        entries: list[EffectiveProgressRow] = []
        for row in self._rows:
            key = progress_runtime_key(row.meta.batch_id, row.meta.profile_id, row.meta.role)
            runtime = self._runtime_by_key.get(key)
            entries.append(
                EffectiveProgressRow(
                    row=row,
                    effective_status=runtime.status if runtime else row.status,
                    effective_converter=runtime.converter if runtime else row.converter,
                    effective_merge=runtime.merge if runtime else row.merge,
                    effective_stage=runtime.stage if runtime else row.stage,
                    effective_notes=runtime.notes if runtime else row.notes,
                    effective_converter_percent=runtime.converter_percent if runtime else None,
                    effective_merge_percent=runtime.merge_percent if runtime else None,
                )
            )
        return entries

    def _matching_effective_rows(self) -> list[EffectiveProgressRow]:
        """Active + Stage filters on effective stages (no Limit slice)."""
        return filter_effective_progress_rows(
            self._effective_rows(),
            active_only=self._active_only.isChecked(),
            stage=self._current_stage_filter(),
            limit=None,
        )

    def _filtered_effective_rows(self) -> list[EffectiveProgressRow]:
        """Active → Stage → Limit on post-overlay effective stages."""
        return filter_effective_progress_rows(
            self._effective_rows(),
            active_only=self._active_only.isChecked(),
            stage=self._current_stage_filter(),
            limit=self._display_limit(),
        )

    def _render(self) -> None:
        self._update_stats()
        self._render_table()
        self._update_export_validation()

    def _profile_for_row(self, row: ProgressRow | None) -> ProfileResponse | None:
        if row is None:
            return None
        _me, profiles, *_rest = self._cache.snapshot_core()
        if not profiles:
            return None
        profile_id = str(row.meta.profile_id or "").strip()
        for profile in profiles:
            if str(profile.id) == profile_id:
                return profile
        return None

    def _update_export_validation(self) -> None:
        from features.video.lib.export_readiness import evaluate_video_export_readiness

        self._warning_banner.set_message("")
        self._warning_banner.hide()
        entry = self._selected_entry
        if entry is None:
            self._detail_card.set_export_issues([])
            return

        coordinator = get_video_pipeline_coordinator()
        auth_blocked = bool(coordinator is not None and coordinator.auth_blocked())
        readiness = evaluate_video_export_readiness(
            entry.row,
            self._profile_for_row(entry.row),
            workspace=get_video_workspace_service().get_workspace_state(),
            progress_load_error=self._progress_load_error if self._is_error else None,
            auth_blocked=auth_blocked,
        )
        if readiness.ready:
            self._detail_card.set_export_issues([])
            return
        self._detail_card.set_export_issues(list(readiness.issues))

    def _render_table(self) -> None:
        filtered = self._filtered_effective_rows()
        if self._loading:
            self._rows_card.show_loading()
            return
        if not filtered:
            self._rows_card.show_empty()
        else:
            self._rows_card.set_syncing_batch_id(self._syncing_batch_id)
            self._detail_card.set_syncing_batch_id(self._syncing_batch_id)
            self._rows_card.set_rows(filtered)
        self._update_meta_label(len(filtered))
        self._sync_selected_detail(filtered)

    def _sync_selected_detail(self, entries: list[EffectiveProgressRow]) -> None:
        """Refresh the inspector from the current rows.

        Polls and the 1s upload tick rebuild the table; if the selected row is
        still present, re-bind it so live YouTube text and server state update
        without requiring a new mouse click.
        """
        current = self._selected_entry
        if current is None:
            return
        meta = current.row.meta
        wanted = (
            str(meta.batch_id or ""),
            str(meta.profile_id or ""),
            str(meta.role or "").strip().upper(),
        )
        for entry in entries:
            emeta = entry.row.meta
            key = (
                str(emeta.batch_id or ""),
                str(emeta.profile_id or ""),
                str(emeta.role or "").strip().upper(),
            )
            if key == wanted:
                self._selected_entry = entry
                self._detail_card.set_entry(entry)
                return

    def _update_meta_label(self, visible_count: int) -> None:
        stage_label = self._stage_filter.currentText()
        loaded_count = len(self._rows)
        visible_suffix = "" if visible_count == 1 else "s"
        if loaded_count and visible_count != loaded_count:
            loaded_suffix = "" if loaded_count == 1 else "s"
            self._meta_label.setText(
                f"{visible_count} visible row{visible_suffix} · "
                f"{loaded_count} loaded row{loaded_suffix} · {stage_label}"
            )
            return
        self._meta_label.setText(
            f"{visible_count} visible row{visible_suffix} · {stage_label}"
        )

    def _update_stats(self) -> None:
        # Stats follow Active + Stage (same set as the table before Limit).
        entries = self._matching_effective_rows()
        active = sum(
            1 for entry in entries if entry.effective_stage.lower() not in {"done", "completed", "error"}
        )
        converter = sum(
            1
            for entry in entries
            if str(entry.effective_stage or "").strip().lower() in {"export", "converter", "merge", "merger"}
        )
        failed = sum(
            1
            for entry in entries
            if entry.effective_stage.lower() == "error"
            or entry.effective_status.lower() == "failed"
        )
        waiting = 0
        if self._image_source_mode == "manual":
            waiting = sum(
                1
                for entry in entries
                if entry.effective_stage.lower() == "image"
                and (
                    inspection := self._manual_inspections.get(
                        manual_inspection_key(
                            entry.row.meta.batch_id,
                            entry.row.meta.profile_id,
                            entry.row.meta.role,
                        )
                    )
                )
                and not inspection.ready
            )
        self._stats_row.set_summary_counts(
            active=active,
            converter=converter,
            waiting=waiting,
            failed=failed,
        )

    def _open_manual_folder(self, directory: str) -> None:
        if not directory:
            return
        from shared.lib.device_workspace_paths import local_run_dir_for_disk

        # Never open another PC's absolute path — resolve under this device's Suno root.
        local_dir = local_run_dir_for_disk(str(directory).strip()) or str(directory).strip()
        ensure_directory(local_dir)
        open_path(local_dir)

    def _download_missing_mp3s(self, row: ProgressRow | None) -> None:
        """Right-click: download only missing MP3s for this row's role (no re-Suno)."""
        if row is None:
            self._show_retry_notice("No row selected.")
            return
        meta = row.meta
        batch_id = str(meta.batch_id or "").strip()
        profile_id = str(meta.profile_id or "").strip()
        if not batch_id or not profile_id:
            self._show_retry_notice("Missing batch/channel id for this row.")
            return
        if self._missing_mp3_worker is not None and self._missing_mp3_worker.isRunning():
            self._show_retry_notice("A missing-MP3 download is already in progress.")
            return
        if self._run_folder_recovery_worker is not None and self._run_folder_recovery_worker.isRunning():
            self._show_retry_notice("A run-folder change is already in progress.")
            return

        from shared.lib.missing_mp3 import count_missing_role_mp3s, resolve_row_local_run_dir

        missing_n = count_missing_role_mp3s(row)
        if missing_n <= 0:
            self._show_retry_notice("No missing MP3s detected for this channel.")
            return
        run_dir = resolve_row_local_run_dir(row)
        if not run_dir:
            self._show_retry_notice("Could not resolve a local run folder on this device.")
            return

        role = str(meta.role or "OK").strip().upper() or "OK"
        suffix = "s" if missing_n != 1 else ""
        self._error_banner.hide()
        self._show_retry_notice(
            f"Downloading {missing_n} missing MP3{suffix} into this PC's run folder…",
            tone="neutral",
        )
        self._start_missing_mp3_download(
            batch_id=batch_id,
            profile_id=profile_id,
            role=role,
            run_dir=run_dir,
        )

    def _maybe_auto_download_missing_mp3s(self) -> None:
        """Auto-run the right-click missing-MP3 recovery — one channel per tick.

        The account-wide pending-download sync is driven by *server* flags, so a
        file missing on this PC (deleted, moved, or pulled on another device)
        never comes back on its own. This reuses the same batch-redownload path
        the manual action uses, with a per-channel cooldown so a track with no
        fetchable URL is not retried in a tight loop.
        """
        if not self._ever_loaded or not self._page_active:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        if self._missing_mp3_worker is not None and self._missing_mp3_worker.isRunning():
            return
        if (
            self._run_folder_recovery_worker is not None
            and self._run_folder_recovery_worker.isRunning()
        ):
            return

        from shared.services.video_pipeline_activity import is_app_quitting

        if is_app_quitting():
            return

        import time

        from shared.lib.missing_mp3 import pick_auto_missing_mp3_target

        target = pick_auto_missing_mp3_target(
            self._rows,
            attempted_at=self._auto_missing_mp3_attempted,
            now=time.monotonic(),
            cooldown_s=self._auto_missing_mp3_cooldown_s,
        )
        if target is None:
            return
        self._auto_missing_mp3_attempted[target.key] = time.monotonic()
        from shared.services.app_logger import log_info

        log_info(
            f"Auto missing-MP3 recovery: {target.missing_n} track(s) for "
            f"batch {target.batch_id} role {target.role}.",
            category="music",
        )
        self._start_missing_mp3_download(
            batch_id=target.batch_id,
            profile_id=target.profile_id,
            role=target.role,
            run_dir=target.run_dir,
        )

    def _start_missing_mp3_download(
        self,
        *,
        batch_id: str,
        profile_id: str,
        role: str,
        run_dir: str,
    ) -> None:
        """Start one missing-MP3 download worker (shared by manual + auto paths)."""
        worker = MissingMp3DownloadWorker(
            self._api,
            batch_id=batch_id,
            profile_id=profile_id,
            role=role,
            run_dir=run_dir,
            parent=self,
        )
        worker.succeeded.connect(self._on_missing_mp3_download_succeeded)
        worker.failed.connect(self._on_missing_mp3_download_failed)
        worker.finished.connect(lambda: setattr(self, "_missing_mp3_worker", None))
        self._missing_mp3_worker = worker
        worker.start()

    def _on_missing_mp3_download_succeeded(self, result: object) -> None:
        if not isinstance(result, MissingMp3DownloadResult):
            self._show_retry_notice("Missing MP3 download finished.", tone="success")
            self.refresh_data()
            return
        if result.total <= 0 and result.downloaded <= 0:
            tone = "warning"
            message = (
                "No fetchable audio URL for the missing track(s). "
                "Try Retry Failed Suno, or wait until Suno finishes that song."
            )
            if result.skipped:
                message = (
                    f"{result.skipped} plan track(s) already on disk. " + message
                )
            self._show_retry_notice(message, tone=tone)
            self.refresh_data()
            return
        tone = "warning" if result.had_any_failure else "success"
        parts = [
            f"Downloaded {result.downloaded}/{result.total} missing MP3"
            f"{'s' if result.total != 1 else ''}"
        ]
        if result.skipped:
            parts.append(f"{result.skipped} already present")
        if result.failed:
            parts.append(f"{result.failed} failed")
        message = ". ".join(parts) + "."
        if result.had_any_failure:
            detail = str(result.first_error or "").strip()
            if detail:
                message += f" {detail}"
            else:
                message += " Check the log for the download error."
            message += " If the audio URL is dead, use Retry Failed Suno."
        self._show_retry_notice(message, tone=tone)
        self.refresh_data()

    def _on_missing_mp3_download_failed(self, message: str) -> None:
        detail = str(message or "").strip() or "Could not download missing MP3s."
        self._show_retry_notice(detail, tone="error")

    def _change_run_folder(self, row: ProgressRow | None) -> None:
        """Move this row's run folder (e.g. off a bad/full drive) and resume.

        Re-downloads already-successful MP3s and images into the new folder without
        re-drafting lyrics/title/album or re-requesting Suno generation.
        """
        if row is None:
            self._show_retry_notice("No row selected.")
            return
        meta = row.meta
        batch_id = str(meta.batch_id or "").strip()
        profile_id = str(meta.profile_id or "").strip()
        if not batch_id or not profile_id:
            self._show_retry_notice("Missing batch/channel id for this row.")
            return
        if self._run_folder_recovery_worker is not None and self._run_folder_recovery_worker.isRunning():
            self._show_retry_notice("A run-folder change is already in progress.")
            return
        if self._missing_mp3_worker is not None and self._missing_mp3_worker.isRunning():
            self._show_retry_notice("A missing-MP3 download is already in progress.")
            return

        from shared.lib.device_workspace_paths import local_run_dir_for_disk, run_key_from_path
        from pathlib import Path as _Path

        current_dir = local_run_dir_for_disk(str(meta.run_dir or "").strip()) or str(meta.run_dir or "").strip()
        picked_root = QFileDialog.getExistingDirectory(
            self,
            "Choose a new drive/folder (the channel and date-album subfolders "
            "will be recreated inside it, same as when a batch is generated)",
            current_dir or "",
        )
        picked_root = str(picked_root or "").strip()
        if not picked_root:
            return
        # The picked folder is a new *base* location, not the exact run folder —
        # recreate the same {channel}/{date_album} structure the pipeline already
        # uses for this row underneath it, instead of dumping files flat into
        # whatever the user picked.
        new_dir = picked_root
        key = run_key_from_path(current_dir) if current_dir else ""
        if key:
            new_dir = str(_Path(picked_root) / _Path(key))
        elif current_dir:
            old_path = _Path(current_dir)
            channel_folder = old_path.parent.name
            album_folder = old_path.name
            if channel_folder and album_folder:
                new_dir = str(_Path(picked_root) / channel_folder / album_folder)
        if current_dir and _same_local_path(new_dir, current_dir):
            self._show_retry_notice("That is already this row's run folder.")
            return

        from shared.services.app_logger import log_info

        log_info(
            f"Change-run-folder requested for batch {batch_id} ({meta.role}): "
            f"{current_dir or '(none)'} -> {new_dir}",
            category="progress",
        )
        self._error_banner.hide()
        self._show_retry_notice(
            "Moving run folder and re-downloading already-successful tracks/images…",
            tone="neutral",
        )
        role = str(meta.role or "OK").strip().upper() or "OK"
        worker = RunFolderRecoveryWorker(
            self._api,
            batch_id=batch_id,
            profile_id=profile_id,
            role=role,
            new_run_dir=new_dir,
            parent=self,
        )
        worker.succeeded.connect(
            lambda result, b=batch_id, p=profile_id, r=role: self._on_change_run_folder_succeeded(result, b, p, r)
        )
        worker.failed.connect(self._on_change_run_folder_failed)
        worker.finished.connect(lambda: setattr(self, "_run_folder_recovery_worker", None))
        self._run_folder_recovery_worker = worker
        worker.start()

    def _on_change_run_folder_succeeded(
        self, result: object, batch_id: str, profile_id: str, role: str
    ) -> None:
        if not isinstance(result, RunFolderRecoveryResult):
            self._show_retry_notice("Run folder updated. Continuing…", tone="success")
        else:
            tone = "warning" if result.had_any_failure else "success"
            message = (
                f"Run folder moved to {result.new_run_dir}. "
                f"MP3s: {result.mp3_downloaded}/{result.mp3_total}, "
                f"images: {result.images_downloaded}/{result.images_total}. Continuing…"
            )
            if result.had_any_failure:
                message += " Some files failed — check the log and retry if needed."
            self._show_retry_notice(message, tone=tone)
        # Don't auto-run the whole pipeline — just refresh, then let the normal
        # Continue Progress resolver decide the next single step (export/merge/etc.)
        # from the row's now-updated run_dir, same as a manual right-click would.
        self._pending_auto_continue_key = (batch_id, profile_id, role)
        self.refresh_data()

    def _on_change_run_folder_failed(self, message: str) -> None:
        detail = str(message or "").strip() or "Could not change the run folder."
        self._show_retry_notice(detail, tone="error")

    def _sync_manual_assets(self, batch_id: str) -> None:
        if not batch_id:
            self._show_retry_notice("Missing batch id for manual sync.")
            return
        if self._sync_worker is not None and self._sync_worker.isRunning():
            self._show_retry_notice("A manual sync is already in progress.")
            return
        self._show_retry_notice("Syncing manual image assets…", tone="neutral")
        self._syncing_batch_id = batch_id
        self._rows_card.set_syncing_batch_id(batch_id)
        self._detail_card.set_syncing_batch_id(batch_id)
        self._render_table()
        worker = SyncManualImageWorker(self._api, batch_id, self)
        worker.succeeded.connect(self._on_manual_sync_succeeded)
        worker.failed.connect(self._on_manual_sync_failed)
        worker.finished.connect(self._clear_sync_state)
        self._sync_worker = worker
        worker.start()

    def _on_manual_sync_succeeded(self, _payload: object) -> None:
        self._show_retry_notice("Manual assets synced. Refreshing progress…", tone="success")
        self.refresh_data()

    def _on_manual_sync_failed(self, message: str) -> None:
        detail = str(message or "").strip() or "Unable to sync manual image assets."
        self._show_retry_notice(detail, tone="error")
        self._clear_sync_state()

    def _retry_images(self, batch_id: str) -> None:
        if not batch_id:
            self._show_retry_notice("Missing batch id for image retry.")
            return
        if self._image_source_mode == "manual":
            self._show_retry_notice("Image retry is not available in manual image mode.")
            return
        if self._image_retry_worker is not None and self._image_retry_worker.isRunning():
            self._show_retry_notice("An image retry is already in progress.")
            return
        from shared.services.app_logger import log_info

        log_info(f"Progress image retry requested for batch {batch_id}.", category="image")
        self._error_banner.hide()
        worker = ImageRetryJobsWorker(
            self._api,
            batch_id=batch_id,
            parent=self,
        )
        worker.succeeded.connect(lambda payload, bid=batch_id: self._on_image_retry_succeeded(bid, payload))
        worker.failed.connect(self._on_image_retry_failed)
        worker.finished.connect(lambda: setattr(self, "_image_retry_worker", None))
        self._image_retry_worker = worker
        worker.start()

    def _enqueue_images(self, batch_id: str) -> None:
        if not batch_id:
            self._show_retry_notice("Missing batch id for image enqueue.")
            return
        if self._image_source_mode == "manual":
            self._show_retry_notice("Image enqueue is not available in manual image mode.")
            return
        if self._image_retry_worker is not None and self._image_retry_worker.isRunning():
            self._show_retry_notice("An image job is already in progress.")
            return
        from shared.services.app_logger import log_info
        from shared.workers.data_workers import EnqueueImageJobsWorker

        log_info(f"Progress image enqueue requested for batch {batch_id}.", category="image")
        self._error_banner.hide()
        worker = EnqueueImageJobsWorker(self._api, [batch_id], parent=self)
        worker.succeeded.connect(lambda _payload: self.refresh_data())
        worker.failed.connect(self._on_image_retry_failed)
        worker.finished.connect(lambda: setattr(self, "_image_retry_worker", None))
        self._image_retry_worker = worker
        worker.start()

    def _on_image_retry_succeeded(self, batch_id: str, payload: object) -> None:
        from shared.models.platform import ImageJobsRetryResponse

        updated = 0
        if isinstance(payload, ImageJobsRetryResponse):
            updated = int(payload.updated or 0)
        if updated > 0:
            self._error_banner.hide()
            self._show_retry_notice(
                f"Retry queued for {updated} image job(s). Refreshing progress…",
                tone="success",
            )
            self.refresh_data()
            return

        if batch_id:
            self._show_retry_notice(
                "No image jobs to retry — queueing image generation…",
                tone="neutral",
            )
            self._enqueue_images(batch_id)
            return

        self._show_retry_notice(
            "No failed image jobs were reset. They may already be pending or running.",
        )
        self.refresh_data()

    def _on_image_retry_failed(self, message: str) -> None:
        detail = str(message or "").strip() or "Unable to retry image jobs."
        self._show_retry_notice(detail)

    def _focus_selected_detail(self) -> None:
        if self._selected_entry is not None:
            self._detail_card.set_entry(self._selected_entry)

    def _on_view_history_requested(self, batch_id: str) -> None:
        text = str(batch_id or "").strip()
        if not text:
            return
        self._show_retry_notice(
            f"Copied batch {text}. Open Music History to find this run.",
            tone="success",
        )

    def _show_retry_notice(self, message: str, *, tone: str = "warning") -> None:
        """Report an action without moving the page layout.

        The inline banner used to push the table down on every progress update;
        feedback now goes to the floating footer badge only.
        """
        from shared.services.action_feedback import notify_action

        text = str(message or "").strip()
        if not text:
            return
        self._error_banner.hide()
        notify_action(text, tone=tone)

    def _retry_failed_drafts(self, batch_id: str, song_ids: list[str]) -> None:
        if not batch_id or not song_ids:
            self._show_retry_notice("No failed drafts to retry.")
            return
        if self._draft_retry_worker is not None and self._draft_retry_worker.isRunning():
            self._show_retry_notice("A draft retry is already in progress.")
            return
        count = len(song_ids)
        suffix = "s" if count != 1 else ""
        self._show_retry_notice(f"Retrying failed drafts for {count} song{suffix}…", tone="neutral")
        worker = BatchRetryDraftsWorker(self._api, batch_id, song_ids, parent=self)
        worker.succeeded.connect(self._on_draft_retry_succeeded)
        worker.failed.connect(self._on_draft_retry_failed)
        worker.finished.connect(lambda: setattr(self, "_draft_retry_worker", None))
        self._draft_retry_worker = worker
        worker.start()

    def _tick_upload_activity(self) -> None:
        """Repaint rows while any upload is moving (storage or provider)."""
        from shared.lib.publish_activity import active

        if not active():
            return
        self._render_table()
        self._announce_selected_row_progress()

    def _profile_uses_native_youtube(self, profile_id: str) -> bool:
        """True when this profile is connected through CAMXORA's own Google client."""
        if not profile_id:
            return False
        try:
            for item in self._api.list_youtube_connections():
                if str(getattr(item, "profile_id", "")) != profile_id:
                    continue
                if str(getattr(item, "status", "")).lower() in {"connected", "active"}:
                    return True
        except Exception:
            # A transient auth/network error must not silently route the upload
            # through the legacy provider (which charges credits and cannot
            # publish). The native worker reports a clear error instead.
            return True
        return False

    def _on_native_upload_progress(self, row: object, sent: object, total: object) -> None:
        try:
            total_bytes = float(total or 0)
            sent_bytes = float(sent or 0)
        except (TypeError, ValueError):
            return
        if total_bytes <= 0:
            return
        percent = int(sent_bytes * 100 / total_bytes)
        meta = getattr(row, "meta", None)
        try:
            if meta is not None:
                percent = max(0, min(100, percent))
                meta.youtube_status = f"uploading {percent}%"
                meta.youtube_pending = 1
                self._render_table()
        except Exception:
            pass

    def _cancel_publish_upload(self, key: str = "") -> None:
        """Stop the upload that owns this row (pipeline or manual)."""
        from shared.lib.publish_activity import cancel as cancel_slot, snapshot

        if key and snapshot(key) is not None:
            if cancel_slot(key):
                self._show_retry_notice("Cancelling the YouTube upload…", tone="neutral")
            else:
                self._show_retry_notice(
                    "That upload has already stopped or finished.", tone="warning"
                )
            return
        worker = self._publish_upload_worker
        if worker is None or not worker.isRunning():
            self._show_retry_notice("No YouTube upload is running.", tone="warning")
            return
        worker.requestInterruption()
        self._show_retry_notice("Cancelling the YouTube upload…", tone="neutral")

    def _upload_row_to_youtube_with_playlist(self, row: object, merged_path: str) -> None:
        """Let the user override the playlist for this single upload."""
        from PySide6.QtWidgets import QInputDialog

        meta = getattr(row, "meta", None)
        profile_id = str(getattr(meta, "profile_id", "") or "").strip()
        options = ["Profile default", "No playlist"]
        values = ["", "__none__"]
        try:
            for item in self._api.list_youtube_playlists(profile_id):
                title = str(getattr(item, "title", "") or "").strip()
                playlist_id = str(getattr(item, "id", "") or "").strip()
                if playlist_id:
                    options.append(title or playlist_id)
                    values.append(playlist_id)
        except Exception as exc:  # noqa: BLE001 - still allow the default
            self._show_retry_notice(
                f"Could not load playlists ({exc}); using the profile default.",
                tone="warning",
            )
        choice, accepted = QInputDialog.getItem(
            self, "Upload to YouTube", "Playlist for this video:", options, 0, False
        )
        if not accepted:
            return
        index = options.index(choice) if choice in options else 0
        override = None if index == 0 else values[index]
        self._upload_row_to_youtube(row, merged_path, playlist_id=override)

    def _upload_row_to_youtube(
        self, row: object, merged_path: str, *, playlist_id: str | None = None
    ) -> None:
        """Manual publish for one finished merge (Progress row action)."""
        from features.workflow.lib.workflow_steps import format_upload_status
        from shared.lib.publish_auto import discover_merged_path, manual_publish_context

        state = format_upload_status(row)
        if state == "Uploading":
            self._show_retry_notice(
                "This video is already uploading to YouTube. Cancel it first to start over.",
                tone="warning",
            )
            return
        if state == "Uploaded":
            self._show_retry_notice("This video is already on YouTube.", tone="neutral")
            return

        if not str(merged_path or "").strip():
            meta = getattr(row, "meta", None)
            merged_path = discover_merged_path(getattr(meta, "run_dir", ""))
        context = manual_publish_context(row, merged_path)
        if context is None:
            self._show_retry_notice(
                "No merged video found for this run yet. Merge it first, then upload.",
                tone="warning",
            )
            return
        if self._publish_upload_worker is not None and self._publish_upload_worker.isRunning():
            self._show_retry_notice("A YouTube upload is already in progress.", tone="warning")
            return
        native_profile_id = str(context.get("profile_id") or "")
        if self._profile_uses_native_youtube(native_profile_id):
            self._show_retry_notice("Uploading straight to YouTube…", tone="neutral")
            worker = YouTubeDirectUploadWorker(
                self._api,
                profile_id=native_profile_id,
                batch_id=str(context.get("batch_id") or ""),
                role=str(context.get("role") or "OK"),
                merged_path=str(context.get("merged_path") or ""),
                playlist_id=playlist_id,
                parent=self,
            )
            worker.status_changed.connect(
                lambda message: self._show_retry_notice(message, tone="neutral")
            )
            worker.progress.connect(
                lambda sent, total: self._on_native_upload_progress(row, sent, total)
            )
            worker.succeeded.connect(
                lambda result: self._show_retry_notice(
                    f"Published to YouTube: {getattr(result, 'get', lambda *_: '')('url') or ''}".strip(),
                    tone="success",
                )
            )
            worker.failed.connect(
                lambda message: self._show_retry_notice(str(message), tone="error")
            )
            worker.finished.connect(lambda: setattr(self, "_publish_upload_worker", None))
            worker.finished.connect(self.refresh_data)
            self._publish_upload_worker = worker
            worker.start()
            return

        self._show_retry_notice(
            "YouTube is not connected for this channel. Open Settings -> Profiles, "
            "select the channel and click Connect YouTube, then upload again.",
            tone="warning",
        )
        return

    def _retry_failed_suno(self, batch_id: str, song_ids: list[str]) -> None:
        if not batch_id or not song_ids:
            self._show_retry_notice("No failed Suno submissions to retry.")
            return
        if self._suno_retry_worker is not None and self._suno_retry_worker.isRunning():
            self._show_retry_notice("A Suno retry is already in progress.")
            return
        count = len(song_ids)
        suffix = "s" if count != 1 else ""
        self._show_retry_notice(f"Retrying failed Suno for {count} song{suffix}…", tone="neutral")
        worker = BatchRetrySunoWorker(self._api, batch_id, song_ids, parent=self)
        worker.succeeded.connect(self._on_suno_retry_succeeded)
        worker.failed.connect(self._on_suno_retry_failed)
        worker.finished.connect(lambda: setattr(self, "_suno_retry_worker", None))
        self._suno_retry_worker = worker
        worker.start()

    def _on_draft_retry_succeeded(self, count: int) -> None:
        queued = int(count or 0)
        if queued <= 0:
            self._show_retry_notice("No draft retries were queued.")
            return
        suffix = "s" if queued != 1 else ""
        self._show_retry_notice(
            f"Queued draft retry for {queued} song{suffix}. Refreshing progress…",
            tone="success",
        )
        self.refresh_data()

    def _on_draft_retry_failed(self, message: str) -> None:
        detail = str(message or "").strip() or "Unable to retry draft generation."
        self._show_retry_notice(detail)

    def _on_suno_retry_succeeded(self, count: int) -> None:
        queued = int(count or 0)
        if queued <= 0:
            self._show_retry_notice("No Suno retries were queued.")
            return
        suffix = "s" if queued != 1 else ""
        self._show_retry_notice(
            f"Queued Suno retry for {queued} song{suffix}. Refreshing progress…",
            tone="success",
        )
        self.refresh_data()

    def _on_suno_retry_failed(self, message: str) -> None:
        detail = str(message or "").strip() or "Unable to retry Suno submission."
        self._show_retry_notice(detail)

    def _clear_sync_state(self) -> None:
        self._syncing_batch_id = ""
        self._sync_worker = None
        self._rows_card.set_syncing_batch_id("")
        self._detail_card.set_syncing_batch_id("")
        self._render_table()

    def _cancel_active_video_job(self, row: ProgressRow | None = None) -> None:
        """Right-click: stop the active local export/merge so another Start Export can run."""
        _ = row  # reserved for future row-scoped cancel; pipeline is single-slot today
        coordinator = get_video_pipeline_coordinator()
        if coordinator is None:
            self._show_retry_notice("Video pipeline is not available yet.", tone="warning")
            return
        if not coordinator.is_busy():
            # Still attempt clear — recovers stale busy flags from a crashed worker.
            cleared = coordinator.cancel_active_export()
            if cleared:
                self._show_retry_notice(
                    "Cleared stuck export state. You can Start Export on another row.",
                    tone="success",
                )
            else:
                self._show_retry_notice(
                    "No active export/merge is running. Use Start Export on a ready row.",
                    tone="neutral",
                )
            self.refresh_data()
            return
        cancelled = coordinator.cancel_active_export()
        if cancelled:
            self._show_retry_notice(
                "Stopping active export/merge… You can start another job when it finishes.",
                tone="success",
            )
        else:
            self._show_retry_notice("Could not cancel the active video job.", tone="warning")
        self.refresh_data()

    def _stop_exporting(self, row: ProgressRow | None = None) -> None:
        """Hard stop + pause auto-video / helper agents until a manual Start."""
        _ = row
        from shared.services.auto_pipeline_pause import pause_auto_pipeline
        from shared.services.shell_status import emit_shell_status

        pause_auto_pipeline("Stopped exporting by user")
        coordinator = get_video_pipeline_coordinator()
        if coordinator is not None:
            coordinator.cancel_active_export()
            # Keep the persistent pause (cancel_active only sets a short cooldown).
            pause_auto_pipeline("Stopped exporting by user")
        emit_shell_status(
            "Exporting stopped. Auto pipeline paused until you Start Export on a row.",
            tone="warning",
        )
        self._show_retry_notice(
            "Exporting stopped. Auto-video and helpers stay paused until you "
            "Start Export, Rebuild, Continue Progress, or Start Merging on a row.",
            tone="success",
        )
        self.refresh_data()

    def _resume_auto_pipeline_for_manual_start(self) -> None:
        from shared.services.auto_pipeline_pause import resume_auto_pipeline
        from shared.services.shell_status import emit_shell_status

        if resume_auto_pipeline():
            emit_shell_status("Auto pipeline resumed (manual start).", tone="neutral")

    def _continue_progress(self, entry: object) -> None:
        """Right-click Continue Progress: advance this row from its current stage."""
        from features.progress.lib.continue_progress import (
            ContinueProgressPlan,
            resolve_continue_progress,
        )
        from shared.lib.manual_asset_paths import manual_inspection_key

        if not isinstance(entry, EffectiveProgressRow):
            self._show_retry_notice("Select a progress row to continue.", tone="warning")
            return

        key = manual_inspection_key(
            entry.row.meta.batch_id,
            entry.row.meta.profile_id,
            entry.row.meta.role,
        )
        plan = resolve_continue_progress(
            entry,
            manual_mode=self._image_source_mode == "manual",
            inspection=self._manual_inspections.get(key),
        )
        self._dispatch_continue_plan(plan)

    def _dispatch_continue_plan(self, plan: object) -> None:
        from features.progress.lib.continue_progress import ContinueProgressPlan

        if not isinstance(plan, ContinueProgressPlan):
            return
        if plan.action == "none":
            self._show_retry_notice(plan.label, tone="neutral")
            return

        if plan.action in {"start_export", "start_merge"}:
            coordinator = get_video_pipeline_coordinator()
            if coordinator is not None and coordinator.is_busy():
                coordinator.cancel_active_export()
                # Live cancel is async — retry shortly instead of failing immediately.
                if coordinator.is_busy():
                    self._pending_continue = plan
                    self._show_retry_notice(
                        "Stopping stuck export… Continue Progress will retry when free.",
                        tone="neutral",
                    )
                    from PySide6.QtCore import QTimer

                    QTimer.singleShot(2_000, self._flush_pending_continue)
                    return
                self._show_retry_notice(
                    "Cleared stuck export state, then continuing…",
                    tone="neutral",
                )

        self._pending_continue = None
        self._resume_auto_pipeline_for_manual_start()
        self._show_retry_notice(f"Continue Progress: {plan.label}…", tone="neutral")
        if plan.action == "retry_drafts":
            self._retry_failed_drafts(plan.batch_id, plan.song_ids)
        elif plan.action == "retry_suno":
            self._retry_failed_suno(plan.batch_id, plan.song_ids)
        elif plan.action == "enqueue_images":
            self._enqueue_images(plan.batch_id)
        elif plan.action == "retry_images":
            self._retry_images(plan.batch_id)
        elif plan.action == "sync_manual":
            self._sync_manual_assets(plan.batch_id)
        elif plan.action == "start_export":
            self._run_video_pipeline_action(plan.row, "repair_export")
        elif plan.action == "start_merge":
            self._run_video_pipeline_action(plan.row, "merge")

    def _flush_pending_continue(self) -> None:
        plan = self._pending_continue
        if plan is None:
            return
        coordinator = get_video_pipeline_coordinator()
        if coordinator is not None and coordinator.is_busy():
            # One more cancel poke, then wait again (up to ~10s total via re-arm).
            coordinator.cancel_active_export()
            attempts = int(getattr(self, "_pending_continue_attempts", 0) or 0) + 1
            self._pending_continue_attempts = attempts
            if attempts < 5:
                from PySide6.QtCore import QTimer

                QTimer.singleShot(2_000, self._flush_pending_continue)
                return
            self._pending_continue = None
            self._pending_continue_attempts = 0
            self._show_retry_notice(
                "Export is still busy. Use Cancel Active Export/Merge, then Continue Progress again.",
                tone="warning",
            )
            return
        self._pending_continue_attempts = 0
        self._dispatch_continue_plan(plan)

    def _run_video_pipeline_action(
        self,
        row: ProgressRow | None,
        action: str,
        *,
        mp3_paths: list[str] | None = None,
    ) -> None:
        if row is None:
            self._show_retry_notice("Select a run before starting video work.", tone="warning")
            return
        self._resume_auto_pipeline_for_manual_start()

        # Merge only needs exported MP4s in the run folder — do not require the
        # Video catalog template (that gate was blocking Start Merging / Continue).
        if action != "merge":
            from features.video.lib.export_readiness import evaluate_video_export_readiness

            readiness = evaluate_video_export_readiness(
                row,
                self._profile_for_row(row),
                workspace=get_video_workspace_service().get_workspace_state(),
                progress_load_error=self._progress_load_error if self._is_error else None,
                auth_blocked=False,
            )
            if not readiness.ready:
                detail = "\n".join(f"• {issue}" for issue in readiness.issues)
                self._show_retry_notice(f"Export not ready:\n{detail}", tone="warning")
                self._update_export_validation()
                return
        else:
            run_dir = str(row.meta.run_dir or "").strip()
            if not run_dir:
                self._show_retry_notice("Merge not ready: run folder path is missing.", tone="warning")
                return
            from pathlib import Path

            from features.video.lib.export_track_health import list_run_mp3_paths
            from features.video.lib.pipeline_merge import list_branch_export_outputs, resolve_merge_run_dir

            if not Path(run_dir).is_dir():
                self._show_retry_notice(f"Merge not ready: run folder does not exist:\n{run_dir}", tone="warning")
                return
            resolved = resolve_merge_run_dir(run_dir, "long") or run_dir
            has_mp4 = bool(
                list_branch_export_outputs(resolved, "long")
                or list_branch_export_outputs(resolved, "reel")
            )
            has_mp3 = bool(list_run_mp3_paths(resolved) or list_run_mp3_paths(run_dir))
            if not has_mp4 and not has_mp3:
                self._show_retry_notice(
                    "Merge not ready: no MP3 or exported MP4 files found in the run folder.",
                    tone="warning",
                )
                return

        coordinator = get_video_pipeline_coordinator()
        if coordinator is None:
            self._show_retry_notice("Video pipeline is not available yet.", tone="warning")
            return
        if coordinator.is_busy():
            self._show_retry_notice(
                "Video pipeline is already running. Right-click a row → "
                "Cancel Active Export/Merge, then Start Export again.",
                tone="warning",
            )
            return
        labels = {
            "force_export": (
                "Force regenerating selected MP4…"
                if mp3_paths
                else "Force regenerating MP4 exports…"
            ),
            "rebuild_export": "Rebuilding missing MP4 exports…",
            "repair_export": "Regenerating missing/broken MP4s…",
            "merge": "Starting video merge…",
        }
        self._show_retry_notice(labels.get(action, "Starting video action…"), tone="neutral")
        coordinator.run_manual_action(row, action, mp3_paths=mp3_paths)  # type: ignore[arg-type]
        self.refresh_data()

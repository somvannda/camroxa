from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from platform_api.middleware.auth import AuthContext, require_admin
from platform_api.repositories.image_prompt_repo import ImagePromptStyleRepository


router = APIRouter(prefix="/admin/image-prompts", tags=["admin"])

PROMPT_TEXT_MAX_CHARS = 20000
VALID_KINDS = {"background", "thumbnail"}


async def _get_image_prompt_repo() -> ImagePromptStyleRepository:
    raise NotImplementedError(
        "ImagePromptStyleRepository dependency not configured. Wire via app.dependency_overrides."
    )


AdminDep = Annotated[AuthContext, Depends(require_admin)]
RepoDep = Annotated[ImagePromptStyleRepository, Depends(_get_image_prompt_repo)]


class ImagePromptStyleItem(BaseModel):
    id: str
    kind: str
    name: str
    prompt_text: str
    text_template: str | None = None
    is_active: bool
    sort_order: int
    notes: str | None = None


class ImagePromptStyleListResponse(BaseModel):
    items: list[ImagePromptStyleItem]


class DeleteAllImagePromptsResponse(BaseModel):
    deleted: int
    kind: str


class ImagePromptReportProfileStyle(BaseModel):
    style_id: str
    kind: str
    name: str
    uses: int
    days_used: int
    first_used_at: datetime | None = None
    last_used_at: datetime | None = None


class ImagePromptReportProfile(BaseModel):
    profile_id: str
    profile_name: str
    user_email: str | None = None
    user_display_name: str | None = None
    logo_available: bool = False
    prompt_uses: int
    distinct_prompts: int
    repeat_uses: int
    first_used_at: datetime | None = None
    last_used_at: datetime | None = None
    styles: list[ImagePromptReportProfileStyle] = Field(default_factory=list)


class ImagePromptReportStyleProfile(BaseModel):
    profile_id: str
    profile_name: str
    user_email: str | None = None
    user_display_name: str | None = None
    logo_available: bool = False
    uses: int
    first_used_at: datetime | None = None
    last_used_at: datetime | None = None


class ImagePromptReportStyle(BaseModel):
    style_id: str
    kind: str
    name: str
    uses: int
    profile_count: int
    first_used_at: datetime | None = None
    last_used_at: datetime | None = None
    profiles: list[ImagePromptReportStyleProfile] = Field(default_factory=list)


class ImagePromptReportByDay(BaseModel):
    usage_date: date
    uses: int


class ImagePromptReportTotals(BaseModel):
    prompt_uses: int = 0
    profiles: int = 0
    prompts_used: int = 0
    repeat_uses: int = 0
    first_used_at: datetime | None = None
    last_used_at: datetime | None = None


class ImagePromptReportFilters(BaseModel):
    kind: str | None = None
    days: int | None = None


class ImagePromptReportResponse(BaseModel):
    generated_at: datetime
    filters: ImagePromptReportFilters
    totals: ImagePromptReportTotals
    profiles: list[ImagePromptReportProfile] = Field(default_factory=list)
    styles: list[ImagePromptReportStyle] = Field(default_factory=list)
    by_day: list[ImagePromptReportByDay] = Field(default_factory=list)


class ImagePromptStyleCreateRequest(BaseModel):
    kind: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1, max_length=120)
    prompt_text: str = Field(..., min_length=1, max_length=PROMPT_TEXT_MAX_CHARS)
    text_template: str | None = Field(default=None, max_length=200)
    is_active: bool = True
    sort_order: int = 0
    notes: str | None = Field(default=None, max_length=1000)


class ImagePromptStyleUpdateRequest(BaseModel):
    kind: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    prompt_text: str | None = Field(default=None, min_length=1, max_length=PROMPT_TEXT_MAX_CHARS)
    text_template: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    sort_order: int | None = None
    notes: str | None = Field(default=None, max_length=1000)


def _raise_migration_needed() -> None:
    raise HTTPException(
        status_code=503,
        detail=(
            "Image prompt storage is not available yet because the database migration "
            "has not been applied. Run `python -m alembic -c platform_api/alembic.ini "
            "upgrade head` from the project root."
        ),
    )


def _handle_storage_error(exc: Exception) -> None:
    if isinstance(exc, asyncpg.exceptions.UndefinedTableError):
        _raise_migration_needed()
    if "image_prompt_styles" in str(exc).lower() and "does not exist" in str(exc).lower():
        _raise_migration_needed()


def _validate_kind(kind: str) -> str:
    value = str(kind or "").strip().lower()
    if value not in VALID_KINDS:
        raise HTTPException(status_code=422, detail="kind must be background or thumbnail.")
    return value


def _validate_text_template(kind: str, template: str | None) -> str | None:
    if template is None:
        return None
    value = str(template).strip()
    if not value:
        return ""
    if kind != "thumbnail":
        raise HTTPException(
            status_code=422,
            detail="text_template is only available for thumbnail styles.",
        )
    unknown = set(re.findall(r"\{([a-zA-Z_]+)\}", value)) - {"title", "album", "channel"}
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=(
                "Unknown text_template token(s): "
                + ", ".join(sorted(unknown))
                + ". Use {title}, {album}, or {channel}."
            ),
        )
    return value


def _item(record: object) -> ImagePromptStyleItem:
    return ImagePromptStyleItem(
        id=record.id,
        kind=record.kind,
        name=record.name,
        prompt_text=record.prompt_text,
        text_template=record.text_template,
        is_active=record.is_active,
        sort_order=record.sort_order,
        notes=record.notes,
    )


def _as_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _build_image_prompt_report(
    *,
    totals: dict[str, Any],
    profiles: list[dict[str, Any]],
    profile_styles: list[dict[str, Any]],
    styles: list[dict[str, Any]],
    style_profiles: list[dict[str, Any]],
    by_day: list[dict[str, Any]],
    generated_at: datetime,
    kind: str | None,
    days: int | None,
) -> ImagePromptReportResponse:
    styles_by_profile: dict[str, list[ImagePromptReportProfileStyle]] = defaultdict(list)
    for row in profile_styles:
        styles_by_profile[str(row.get("profile_id") or "")].append(
            ImagePromptReportProfileStyle(
                style_id=str(row.get("style_id") or ""),
                kind=str(row.get("kind") or ""),
                name=str(row.get("name") or ""),
                uses=_as_int(row.get("uses")),
                days_used=_as_int(row.get("days_used")),
                first_used_at=row.get("first_used_at"),
                last_used_at=row.get("last_used_at"),
            )
        )

    profiles_by_style: dict[str, list[ImagePromptReportStyleProfile]] = defaultdict(list)
    for row in style_profiles:
        profiles_by_style[str(row.get("style_id") or "")].append(
            ImagePromptReportStyleProfile(
                profile_id=str(row.get("profile_id") or ""),
                profile_name=str(row.get("profile_name") or ""),
                user_email=row.get("user_email"),
                user_display_name=row.get("user_display_name"),
                logo_available=bool(row.get("logo_available")),
                uses=_as_int(row.get("uses")),
                first_used_at=row.get("first_used_at"),
                last_used_at=row.get("last_used_at"),
            )
        )

    profile_items = [
        ImagePromptReportProfile(
            profile_id=str(row.get("profile_id") or ""),
            profile_name=str(row.get("profile_name") or ""),
            user_email=row.get("user_email"),
            user_display_name=row.get("user_display_name"),
            logo_available=bool(row.get("logo_available")),
            prompt_uses=_as_int(row.get("prompt_uses")),
            distinct_prompts=_as_int(row.get("distinct_prompts")),
            repeat_uses=_as_int(row.get("repeat_uses")),
            first_used_at=row.get("first_used_at"),
            last_used_at=row.get("last_used_at"),
            styles=styles_by_profile.get(str(row.get("profile_id") or ""), []),
        )
        for row in profiles
    ]

    style_items = [
        ImagePromptReportStyle(
            style_id=str(row.get("style_id") or ""),
            kind=str(row.get("kind") or ""),
            name=str(row.get("name") or ""),
            uses=_as_int(row.get("uses")),
            profile_count=_as_int(row.get("profile_count")),
            first_used_at=row.get("first_used_at"),
            last_used_at=row.get("last_used_at"),
            profiles=profiles_by_style.get(str(row.get("style_id") or ""), []),
        )
        for row in styles
    ]

    day_items: list[ImagePromptReportByDay] = []
    for row in by_day:
        usage_date = _as_date(row.get("usage_date"))
        if usage_date is None:
            continue
        day_items.append(
            ImagePromptReportByDay(
                usage_date=usage_date,
                uses=_as_int(row.get("uses")),
            )
        )

    return ImagePromptReportResponse(
        generated_at=generated_at,
        filters=ImagePromptReportFilters(kind=kind, days=days),
        totals=ImagePromptReportTotals(
            prompt_uses=_as_int(totals.get("prompt_uses")),
            profiles=_as_int(totals.get("profiles")),
            prompts_used=_as_int(totals.get("prompts_used")),
            repeat_uses=_as_int(totals.get("repeat_uses")),
            first_used_at=totals.get("first_used_at"),
            last_used_at=totals.get("last_used_at"),
        ),
        profiles=profile_items,
        styles=style_items,
        by_day=day_items,
    )


@router.get("", response_model=ImagePromptStyleListResponse)
async def list_image_prompts(
    _ctx: AdminDep,
    repo: RepoDep,
    kind: str | None = None,
) -> ImagePromptStyleListResponse:
    try:
        styles = await repo.list_all(kind=_validate_kind(kind) if kind else None)
    except Exception as exc:
        _handle_storage_error(exc)
        raise
    return ImagePromptStyleListResponse(items=[_item(style) for style in styles])


@router.get("/reports", response_model=ImagePromptReportResponse)
async def get_image_prompt_reports(
    _ctx: AdminDep,
    repo: RepoDep,
    kind: str | None = None,
    days: int | None = None,
) -> ImagePromptReportResponse:
    """Library-prompt usage by channel profile, prompt, and day."""
    kind_value = _validate_kind(kind) if kind else None
    days_value: int | None = None
    if days is not None:
        if days <= 0:
            raise HTTPException(status_code=422, detail="days must be greater than 0.")
        days_value = min(int(days), 3650)
    since = (
        datetime.now(timezone.utc) - timedelta(days=days_value)
        if days_value is not None
        else None
    )
    generated_at = datetime.now(timezone.utc)
    try:
        totals = await repo.report_totals(kind=kind_value, since=since)
        profiles = await repo.report_profiles(kind=kind_value, since=since)
        profile_styles = await repo.report_profile_styles(kind=kind_value, since=since)
        styles = await repo.report_styles(kind=kind_value, since=since)
        style_profiles = await repo.report_style_profiles(kind=kind_value, since=since)
        by_day = await repo.report_by_day(kind=kind_value, since=since)
    except Exception as exc:
        _handle_storage_error(exc)
        raise
    return _build_image_prompt_report(
        totals=totals,
        profiles=profiles,
        profile_styles=profile_styles,
        styles=styles,
        style_profiles=style_profiles,
        by_day=by_day,
        generated_at=generated_at,
        kind=kind_value,
        days=days_value,
    )


@router.delete("", response_model=DeleteAllImagePromptsResponse)
async def delete_all_image_prompts(
    _ctx: AdminDep,
    repo: RepoDep,
    kind: str,
) -> DeleteAllImagePromptsResponse:
    """Delete every prompt style of one kind. Existing image jobs keep their prompt."""
    kind_value = _validate_kind(kind)
    try:
        deleted = await repo.delete_all(kind=kind_value)
    except Exception as exc:
        _handle_storage_error(exc)
        raise
    return DeleteAllImagePromptsResponse(deleted=deleted, kind=kind_value)


@router.post("", response_model=ImagePromptStyleItem)
async def create_image_prompt(
    _ctx: AdminDep,
    repo: RepoDep,
    request: ImagePromptStyleCreateRequest,
) -> ImagePromptStyleItem:
    kind = _validate_kind(request.kind)
    text_template = _validate_text_template(kind, request.text_template)
    prompt_text = request.prompt_text.strip()
    name = request.name.strip()
    if not prompt_text:
        raise HTTPException(status_code=422, detail="prompt_text cannot be blank.")
    if not name:
        raise HTTPException(status_code=422, detail="name cannot be blank.")
    try:
        style = await repo.create(
            kind=kind,
            name=name,
            prompt_text=prompt_text,
            text_template=text_template,
            is_active=request.is_active,
            sort_order=int(request.sort_order or 0),
            notes=(request.notes or "").strip() or None,
        )
    except Exception as exc:
        _handle_storage_error(exc)
        raise
    if style is None:
        raise HTTPException(status_code=500, detail="Could not create image prompt style.")
    return _item(style)


@router.patch("/{style_id}", response_model=ImagePromptStyleItem)
async def update_image_prompt(
    _ctx: AdminDep,
    repo: RepoDep,
    style_id: str,
    request: ImagePromptStyleUpdateRequest,
) -> ImagePromptStyleItem:
    kind = _validate_kind(request.kind) if request.kind else None
    if kind == "background":
        text_template = ""
    elif request.text_template is not None:
        text_template = _validate_text_template(kind or "thumbnail", request.text_template)
    else:
        text_template = None
    if request.name is not None and not request.name.strip():
        raise HTTPException(status_code=422, detail="name cannot be blank.")
    if request.prompt_text is not None and not request.prompt_text.strip():
        raise HTTPException(status_code=422, detail="prompt_text cannot be blank.")
    try:
        style = await repo.update(
            style_id,
            kind=kind,
            name=(
                request.name.strip() if request.name is not None else None
            ),
            prompt_text=(
                request.prompt_text.strip() if request.prompt_text is not None else None
            ),
            text_template=text_template,
            is_active=request.is_active,
            sort_order=request.sort_order,
            notes=(
                (request.notes or "").strip() or None
                if request.notes is not None
                else None
            ),
        )
    except Exception as exc:
        _handle_storage_error(exc)
        raise
    if style is None:
        raise HTTPException(status_code=404, detail="Image prompt style not found.")
    return _item(style)


@router.delete("/{style_id}")
async def delete_image_prompt(
    _ctx: AdminDep,
    repo: RepoDep,
    style_id: str,
) -> dict[str, bool]:
    try:
        deleted = await repo.delete(style_id)
    except Exception as exc:
        _handle_storage_error(exc)
        raise
    if not deleted:
        raise HTTPException(status_code=404, detail="Image prompt style not found.")
    return {"ok": True}

class ImagePromptImportResponse(BaseModel):
    inserted_background: int = 0
    inserted_thumbnail: int = 0
    skipped_existing: int = 0
    skipped_empty: int = 0
    errors: list[str] = Field(default_factory=list)


def _decode_text(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _normalize_prompt(value: object) -> str:
    text = str(value or "").strip()
    return re.sub(r"\s+", " ", text)


def _import_key(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower()


def _rows_from_csv(raw: bytes) -> list[list[object]]:
    text = _decode_text(raw)
    return [list(row) for row in csv.reader(io.StringIO(text))]


def _rows_from_xlsx(raw: bytes) -> list[list[object]]:
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    sheet = workbook.active
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def _rows_from_xls(raw: bytes) -> list[list[object]]:
    import xlrd

    workbook = xlrd.open_workbook(file_contents=raw)
    sheet = workbook.sheet_by_index(0)
    return [sheet.row_values(index) for index in range(sheet.nrows)]


def _rows_from_json(raw: bytes) -> list[list[object]]:
    data = json.loads(_decode_text(raw))
    if isinstance(data, dict):
        data = data.get("items") or data.get("prompts") or data.get("rows") or [data]
    if not isinstance(data, list):
        raise ValueError("JSON must be a list of rows or objects.")
    rows: list[list[object]] = []
    for item in data:
        if isinstance(item, dict):
            rows.append(
                [
                    item.get("background", item.get("background_prompt", "")),
                    item.get("thumbnail", item.get("thumbnail_prompt", "")),
                ]
            )
        elif isinstance(item, (list, tuple)):
            rows.append(list(item))
        else:
            rows.append([item])
    return rows


def _import_rows(filename: str, raw: bytes) -> list[tuple[int, str, str]]:
    lower = str(filename or "").lower()
    if lower.endswith(".csv") or lower.endswith(".tsv"):
        rows = _rows_from_csv(raw)
    elif lower.endswith(".xlsx") or lower.endswith(".xlsm"):
        rows = _rows_from_xlsx(raw)
    elif lower.endswith(".xls"):
        rows = _rows_from_xls(raw)
    elif lower.endswith(".json"):
        rows = _rows_from_json(raw)
    else:
        raise ValueError("Use a .csv, .xls, .xlsx, or .json file.")

    if not rows:
        return []

    header = [str(cell or "").strip().lower() for cell in rows[0]]
    has_header = any(cell in {"background", "thumbnail"} for cell in header)
    bg_index = header.index("background") if "background" in header else None
    th_index = header.index("thumbnail") if "thumbnail" in header else None
    start = 1 if has_header else 0
    parsed: list[tuple[int, str, str]] = []
    for row_number, row in enumerate(rows[start:], start=start + 1):
        if not row or all(not str(cell or "").strip() for cell in row):
            continue
        if bg_index is not None or th_index is not None:
            background = row[bg_index] if bg_index is not None and bg_index < len(row) else ""
            thumbnail = row[th_index] if th_index is not None and th_index < len(row) else ""
        elif len(row) >= 3:
            background, thumbnail = row[1], row[2]
        elif len(row) == 2:
            background, thumbnail = row[0], row[1]
        else:
            background, thumbnail = row[0], ""
        parsed.append(
            (
                row_number,
                _normalize_prompt(background),
                _normalize_prompt(thumbnail),
            )
        )
    return parsed


def _unique_name(base: str, existing: set[str]) -> str:
    candidate = base
    counter = 2
    while candidate.lower() in existing:
        candidate = f"{base} ({counter})"
        counter += 1
    existing.add(candidate.lower())
    return candidate


@router.post("/import", response_model=ImagePromptImportResponse)
async def import_image_prompts(
    _ctx: AdminDep,
    repo: RepoDep,
    file: UploadFile = File(...),
) -> ImagePromptImportResponse:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=422, detail="The uploaded file is empty.")
    try:
        rows = _import_rows(file.filename or "", raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Could not read the upload: {type(exc).__name__}: {exc}",
        ) from exc

    try:
        existing = await repo.list_all()
    except Exception as exc:
        _handle_storage_error(exc)
        raise

    existing_keys = {
        (str(style.kind).lower(), _import_key(style.prompt_text))
        for style in existing
    }
    existing_names = {style.name.lower() for style in existing}
    result = ImagePromptImportResponse()

    for row_number, background, thumbnail in rows:
        for kind, text in (("background", background), ("thumbnail", thumbnail)):
            if not text:
                result.skipped_empty += 1
                continue
            if len(text) > PROMPT_TEXT_MAX_CHARS:
                result.errors.append(
                    f"Row {row_number} {kind}: prompt exceeds {PROMPT_TEXT_MAX_CHARS} characters."
                )
                continue
            key = (kind, _import_key(text))
            if key in existing_keys:
                result.skipped_existing += 1
                continue
            base = f"Imported {'BG' if kind == 'background' else 'TH'} {row_number:03d}"
            name = _unique_name(base, existing_names)
            try:
                created = await repo.create(
                    kind=kind,
                    name=name,
                    prompt_text=text,
                    is_active=True,
                    sort_order=row_number,
                    notes=f"Imported from {file.filename or 'upload'}",
                )
            except Exception as exc:
                _handle_storage_error(exc)
                result.errors.append(f"Row {row_number} {kind}: {type(exc).__name__}: {exc}")
                continue
            if created is None:
                result.errors.append(f"Row {row_number} {kind}: insert failed.")
                continue
            existing_keys.add(key)
            if kind == "background":
                result.inserted_background += 1
            else:
                result.inserted_thumbnail += 1

    return result

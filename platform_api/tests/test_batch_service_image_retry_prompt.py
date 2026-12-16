from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from platform_api.models.domain import Batch, ImageJob, Song
from platform_api.models.enums import ChannelRole, ImageKind, TaskStatus
from platform_api.repositories.image_prompt_repo import ImagePromptStyleRecord
from platform_api.services.batch_service import BatchService
from platform_api.services.image_prompt_library import ImagePromptLibraryService


def _image_job(**kwargs):
    return ImageJob(
        id=kwargs.pop("id", uuid4()),
        user_id=kwargs.pop("user_id", uuid4()),
        batch_id=kwargs.pop("batch_id", uuid4()),
        profile_id=kwargs.pop("profile_id", uuid4()),
        song_id=kwargs.pop("song_id", uuid4()),
        kind=kwargs.pop("kind", ImageKind.BACKGROUND),
        channel_role=kwargs.pop("channel_role", ChannelRole.OK),
        resolution=kwargs.pop("resolution", "1920x1080"),
        status=TaskStatus.SUCCESS,
        **kwargs,
    )


class _PromptRepo:
    def __init__(self, styles: list[ImagePromptStyleRecord]) -> None:
        self.styles = styles
        self.excludes: list[list[str]] = []

    async def list_active(self, *, kind, text_mode=None, tag=None):
        return [style for style in self.styles if style.kind == kind]

    async def count_active(self):
        return {
            kind: len([style for style in self.styles if style.kind == kind])
            for kind in ("background", "thumbnail")
        }

    async def get_by_id(self, style_id):
        for style in self.styles:
            if style.id == str(style_id):
                return style
        return None

    async def pick_rotating_style(
        self,
        *,
        user_id,
        kind,
        active_ids,
        exclude_ids=None,
        batch_id=None,
    ):
        excluded = [str(value) for value in (exclude_ids or [])]
        self.excludes.append(excluded)
        for style_id in active_ids:
            if str(style_id) not in excluded:
                return str(style_id)
        return str(active_ids[0])


def _library(styles: list[ImagePromptStyleRecord]):
    repo = _PromptRepo(styles)
    return repo, ImagePromptLibraryService(repo=repo)


def _retry_service(*, jobs, styles, settings=None, profile=None, batch=None):
    joined_styles = list(styles)
    repo, library = _library(joined_styles)
    batch_repo = AsyncMock()
    batch_repo.get_image_jobs_for_user = AsyncMock(return_value=list(jobs))
    batch_repo.get_batch_by_id = AsyncMock(
        return_value=batch
        or Batch(
            id=jobs[0].batch_id,
            user_id=jobs[0].user_id,
            ok_profile_id=jobs[0].profile_id,
        )
    )
    batch_repo.get_song_by_id = AsyncMock(
        return_value=Song(
            id=jobs[0].song_id,
            batch_id=jobs[0].batch_id,
            user_id=jobs[0].user_id,
            title="Chrome Veins",
            album="Bass Drive",
            status=TaskStatus.SUCCESS,
        )
    )
    batch_repo.update_image_job_prompt = AsyncMock()
    profile_repo = AsyncMock()
    profile_repo.get_by_id = AsyncMock(
        return_value=profile
        or type(
            "Profile",
            (),
            {
                "name": "Primary",
                "image_config": {
                    "background_prompt": "profile bg",
                    "thumbnail_prompt": "profile th",
                },
            },
        )()
    )
    settings_service = AsyncMock()
    settings_service.get_merged_settings = AsyncMock(
        return_value=settings
        or {
            "imageBackgroundSourceMode": "prompt_only",
            "imageThumbnailSourceMode": "prompt_only",
            "imageBackgroundPromptSource": "admin_library",
            "imageThumbnailPromptSource": "admin_library",
            "thumbnailReferenceMode": "background_text",
        }
    )
    service = BatchService(
        batch_repo=batch_repo,
        credit_service=AsyncMock(),
        pricing_service=AsyncMock(),
        generation_service=AsyncMock(),
        profile_repo=profile_repo,
        ai_routing_service=AsyncMock(),
        prompt_service=AsyncMock(),
        settings_service=settings_service,
        enforcement_service=AsyncMock(),
    )
    service._image_prompt_library = library
    return service, repo, batch_repo


def _style(kind: str, name: str, order: int, text: str | None = None):
    return ImagePromptStyleRecord(
        id=str(uuid4()),
        kind=kind,
        name=name,
        prompt_text=text or f"{name} prompt in 16:9 widescreen format",
        sort_order=order,
    )


@pytest.mark.asyncio
async def test_refresh_image_job_prompts_for_retry_updates_job_prompt() -> None:
    user_id = uuid4()
    job_id = uuid4()
    song_id = uuid4()
    profile_id = uuid4()
    batch_id = uuid4()

    song = Song(
        id=song_id,
        batch_id=batch_id,
        user_id=user_id,
        title="Chrome Veins",
        album="Bass Drive",
        status=TaskStatus.SUCCESS,
    )
    profile = type(
        "Profile",
        (),
        {
            "image_config": {
                "background_prompt": "profile bg",
                "thumbnail_prompt": "profile th",
            }
        },
    )()
    job = ImageJob(
        id=job_id,
        song_id=song_id,
        user_id=user_id,
        batch_id=batch_id,
        profile_id=profile_id,
        kind=ImageKind.BACKGROUND,
        channel_role=ChannelRole.OK,
        prompt=None,
        status=TaskStatus.FAILED,
    )

    batch_repo = AsyncMock()
    batch_repo.get_image_jobs_for_user = AsyncMock(return_value=[job])
    batch_repo.get_song_by_id = AsyncMock(return_value=song)
    batch_repo.update_image_job_prompt = AsyncMock()

    profile_repo = AsyncMock()
    profile_repo.get_by_id = AsyncMock(return_value=profile)

    settings_service = AsyncMock()
    settings_service.get_merged_settings = AsyncMock(
        return_value={"imageBackgroundPrompt": "user bg prompt"}
    )

    service = BatchService(
        batch_repo=batch_repo,
        credit_service=AsyncMock(),
        pricing_service=AsyncMock(),
        generation_service=AsyncMock(),
        profile_repo=profile_repo,
        ai_routing_service=AsyncMock(),
        prompt_service=AsyncMock(),
        settings_service=settings_service,
        enforcement_service=AsyncMock(),
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(user_id),
        job_ids=[str(job_id)],
    )

    assert refreshed == 1
    batch_repo.update_image_job_prompt.assert_awaited_once()
    assert "user bg prompt" in batch_repo.update_image_job_prompt.await_args.kwargs["prompt"]


@pytest.mark.asyncio
async def test_force_regenerate_background_picks_different_style() -> None:
    old_style = _style("background", "Imported BG 001", 1, "BG OLD prompt")
    new_style = _style("background", "Imported BG 002", 2, "BG NEW prompt")
    job = _image_job(
        prompt="BG OLD prompt",
        prompt_style_id=UUID(old_style.id),
    )
    service, repo, batch_repo = _retry_service(
        jobs=[job], styles=[old_style, new_style]
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(job.user_id),
        job_ids=[str(job.id)],
        batch_id=str(job.batch_id),
        force=True,
    )

    assert refreshed == 1
    kwargs = batch_repo.update_image_job_prompt.await_args.kwargs
    assert kwargs["prompt_style_id"] == UUID(new_style.id)
    assert "BG NEW prompt" in kwargs["prompt"]
    assert old_style.id in repo.excludes[0]


@pytest.mark.asyncio
async def test_force_regenerate_skips_near_duplicate_subject_cluster() -> None:
    old_style = _style(
        "background",
        "Imported BG 893",
        1,
        "Create an EDM Bass Drive background in 16:9 widescreen format. "
        "MAIN SUBJECT: A stunning pearl-white Lamborghini Revuelto-inspired "
        "futuristic hypercar, viewed from a dramatic low front three-quarter "
        "angle. Sharp icy-blue LED headlights and carbon-fiber hood.",
    )
    near_duplicate = _style(
        "background",
        "Imported BG 1018",
        2,
        "Create an EDM Bass Drive background in 16:9 widescreen format. "
        "MAIN SUBJECT: A stunning pearl-white Lamborghini Revuelto-inspired "
        "futuristic hypercar, viewed from a dramatic low front three-quarter "
        "angle. Sharp electric-blue LED headlights and sculpted carbon-fiber hood.",
    )
    distinct = _style(
        "background",
        "Imported BG 1018B",
        3,
        "Create an EDM Bass Drive background in 16:9 widescreen format. "
        "MAIN SUBJECT: A stunning glossy midnight-black Dodge Challenger SRT "
        "Hellcat-inspired American muscle car, viewed from a dramatic low rear "
        "three-quarter angle. Wide rear wing and red LED taillights.",
    )
    job = _image_job(
        prompt=old_style.prompt_text,
        prompt_style_id=UUID(old_style.id),
    )
    service, repo, batch_repo = _retry_service(
        jobs=[job], styles=[old_style, near_duplicate, distinct]
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(job.user_id),
        job_ids=[str(job.id)],
        batch_id=str(job.batch_id),
        force=True,
    )

    assert refreshed == 1
    kwargs = batch_repo.update_image_job_prompt.await_args.kwargs
    assert kwargs["prompt_style_id"] == UUID(distinct.id)
    assert kwargs["prompt_style_id"] != UUID(near_duplicate.id)
    assert near_duplicate.id in repo.excludes[0]


@pytest.mark.asyncio
async def test_force_regenerate_thumbnail_shares_new_style_across_portrait_and_landscape() -> None:
    background_style = _style("background", "Imported BG 001", 1, "BG A prompt")
    paired_old = _style("thumbnail", "Imported TH 001", 1, "TH OLD prompt")
    other_thumb = _style("thumbnail", "Imported TH 002", 2, "TH NEW prompt")
    background_job = _image_job(
        kind=ImageKind.BACKGROUND,
        prompt="BG A prompt",
        prompt_style_id=UUID(background_style.id),
    )
    landscape = _image_job(
        kind=ImageKind.THUMBNAIL,
        user_id=background_job.user_id,
        batch_id=background_job.batch_id,
        profile_id=background_job.profile_id,
        song_id=background_job.song_id,
        prompt="TH OLD prompt",
        prompt_style_id=UUID(paired_old.id),
        thumbnail_mode="background_text",
        resolution="1920x1080",
    )
    portrait = _image_job(
        kind=ImageKind.THUMBNAIL,
        user_id=background_job.user_id,
        batch_id=background_job.batch_id,
        profile_id=background_job.profile_id,
        song_id=background_job.song_id,
        prompt="TH OLD prompt",
        prompt_style_id=UUID(paired_old.id),
        thumbnail_mode="background_text",
        resolution="1080x1920",
    )
    service, _, batch_repo = _retry_service(
        jobs=[background_job, landscape, portrait],
        styles=[background_style, paired_old, other_thumb],
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(background_job.user_id),
        job_ids=[str(landscape.id), str(portrait.id)],
        batch_id=str(background_job.batch_id),
        force=True,
    )

    assert refreshed == 2
    calls = batch_repo.update_image_job_prompt.await_args_list
    assert {call.kwargs["prompt_style_id"] for call in calls} == {
        UUID(other_thumb.id)
    }
    for call in calls:
        assert "TH NEW prompt" in call.kwargs["prompt"]


@pytest.mark.asyncio
async def test_force_regenerate_background_shares_new_style_across_portrait_and_landscape() -> None:
    old_style = _style("background", "Imported BG 001", 1, "BG OLD prompt")
    new_style = _style("background", "Imported BG 002", 2, "BG NEW prompt")
    landscape = _image_job(
        prompt="BG OLD prompt",
        prompt_style_id=UUID(old_style.id),
        resolution="1920x1080",
    )
    portrait = _image_job(
        user_id=landscape.user_id,
        batch_id=landscape.batch_id,
        profile_id=landscape.profile_id,
        song_id=landscape.song_id,
        prompt="BG OLD prompt",
        prompt_style_id=UUID(old_style.id),
        resolution="1080x1920",
    )
    service, _, batch_repo = _retry_service(
        jobs=[landscape, portrait], styles=[old_style, new_style]
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(landscape.user_id),
        job_ids=[str(landscape.id), str(portrait.id)],
        batch_id=str(landscape.batch_id),
        force=True,
    )

    assert refreshed == 2
    calls = batch_repo.update_image_job_prompt.await_args_list
    assert len(calls) == 2
    assert {call.kwargs["prompt_style_id"] for call in calls} == {UUID(new_style.id)}
    for call in calls:
        assert "BG NEW prompt" in call.kwargs["prompt"]


@pytest.mark.asyncio
async def test_force_regenerate_thumbnail_does_not_reuse_paired_style() -> None:
    background_style = _style("background", "Imported BG 001", 1, "BG A prompt")
    paired_old = _style("thumbnail", "Imported TH 001", 1, "TH OLD prompt")
    other_thumb = _style("thumbnail", "Imported TH 002", 2, "TH NEW prompt")
    background_job = _image_job(
        kind=ImageKind.BACKGROUND,
        prompt="BG A prompt",
        prompt_style_id=UUID(background_style.id),
    )
    thumb_job = _image_job(
        kind=ImageKind.THUMBNAIL,
        user_id=background_job.user_id,
        batch_id=background_job.batch_id,
        profile_id=background_job.profile_id,
        song_id=background_job.song_id,
        prompt="TH OLD prompt",
        prompt_style_id=UUID(paired_old.id),
        thumbnail_mode="background_text",
    )
    service, _, batch_repo = _retry_service(
        jobs=[background_job, thumb_job],
        styles=[background_style, paired_old, other_thumb],
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(thumb_job.user_id),
        job_ids=[str(thumb_job.id)],
        batch_id=str(thumb_job.batch_id),
        force=True,
    )

    assert refreshed == 1
    kwargs = batch_repo.update_image_job_prompt.await_args.kwargs
    assert kwargs["prompt_style_id"] == UUID(other_thumb.id)
    assert kwargs["prompt_style_id"] != UUID(paired_old.id)
    assert "TH NEW prompt" in kwargs["prompt"]


@pytest.mark.asyncio
async def test_force_regenerate_both_pairs_new_thumbnail_with_new_background() -> None:
    old_bg = _style("background", "Imported BG 001", 1, "BG A prompt")
    new_bg = _style("background", "Imported BG 002", 2, "BG NEW prompt")
    old_th = _style("thumbnail", "Imported TH 001", 1, "TH OLD prompt")
    new_th = _style("thumbnail", "Imported TH 002", 2, "TH NEW prompt")
    bg_job = _image_job(prompt="BG A prompt", prompt_style_id=UUID(old_bg.id))
    th_job = _image_job(
        kind=ImageKind.THUMBNAIL,
        user_id=bg_job.user_id,
        batch_id=bg_job.batch_id,
        profile_id=bg_job.profile_id,
        song_id=bg_job.song_id,
        prompt="TH OLD prompt",
        prompt_style_id=UUID(old_th.id),
        thumbnail_mode="background_text",
    )
    service, _, batch_repo = _retry_service(
        jobs=[bg_job, th_job], styles=[old_bg, new_bg, old_th, new_th]
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(bg_job.user_id),
        job_ids=[str(bg_job.id), str(th_job.id)],
        batch_id=str(bg_job.batch_id),
        force=True,
    )

    assert refreshed == 2
    updated = {
        call.args[0]: call.kwargs["prompt_style_id"]
        for call in batch_repo.update_image_job_prompt.await_args_list
    }
    assert updated[bg_job.id] == UUID(new_bg.id)
    assert updated[th_job.id] == UUID(new_th.id)
    assert updated[th_job.id] != UUID(old_th.id)


@pytest.mark.asyncio
async def test_normal_retry_keeps_library_prompt_and_style() -> None:
    old_style = _style("background", "Imported BG 001", 1, "BG OLD prompt")
    new_style = _style("background", "Imported BG 002", 2, "BG NEW prompt")
    job = _image_job(prompt="BG OLD prompt", prompt_style_id=UUID(old_style.id))
    service, _, batch_repo = _retry_service(
        jobs=[job], styles=[old_style, new_style]
    )

    refreshed = await service.refresh_image_job_prompts_for_retry(
        user_id=str(job.user_id),
        job_ids=[str(job.id)],
        batch_id=str(job.batch_id),
        force=False,
    )

    assert refreshed == 0
    batch_repo.update_image_job_prompt.assert_not_awaited()

# Fix: adapt preset image prompts to the target aspect ratio

**Date:** 2026-12-16
**Surface:** `platform_api` (backend-only; applies to desktop 2.6.0)

## Why

The admin image prompt library stores prompts authored for long 16:9 videos.
Production rows contain phrases such as `in 16:9 widescreen format`,
`Maintain a clean 16:9 widescreen background image`, `wide 16:9 frame`, and
`Professional YouTube thumbnail, 16:9 aspect ratio`. Sending those prompts
unchanged to a `1080x1920` portrait job conflicted with the target resolution.

## Fix

New `platform_api/services/image_prompt_resolution.py` rewrites only the
aspect/resolution wording in a prompt (16:9 ↔ 9:16, widescreen ↔ vertical
portrait, explicit WxH resolution tokens) while preserving the subject, scene,
style, lighting, and requested thumbnail text.

Applied at every prompt path:

- image job creation (background and thumbnail, including portrait clones),
- manual image generation,
- retry prompt refresh,
- runtime before sending to the provider (also covers retries of jobs created
  before this fix).

Thumbnail prompts also keep the existing aspect-aware typography fit rules
(`Fit rule (9:16)` / `Text size rules (9:16)`) on top of the rewritten preset
copy.

## Tests

```bash
python -m pytest \
  platform_api/tests/test_batch_service.py \
  platform_api/tests/test_thumbnail_composite.py \
  platform_api/tests/test_thumbnail_text_lockup.py \
  platform_api/tests/test_image_job_service.py \
  platform_api/tests/test_image_job_source_remap.py \
  platform_api/tests/test_channel_asset_service.py -q
# 101 passed
```

New tests verify real production preset wording is converted to portrait
without leftover `16:9`/`widescreen`/`1920x1080`, landscape prompts are
unchanged, and batch portrait background/thumbnail jobs carry the adapted
prompt while keeping the same subject/style/text.

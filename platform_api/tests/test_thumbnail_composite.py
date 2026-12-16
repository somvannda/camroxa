from __future__ import annotations

from io import BytesIO

from PIL import Image

from platform_api.services.thumbnail_composite import (
    build_thumbnail_overlay_input_png,
    compose_thumbnail_onto_background,
    enrich_background_prompt,
    enrich_thumbnail_background_text_prompt,
    enrich_thumbnail_prompt,
    normalize_thumbnail_reference_mode,
)


def test_normalize_thumbnail_reference_mode_defaults_to_background_text() -> None:
    assert normalize_thumbnail_reference_mode(None) == "background_text"
    assert normalize_thumbnail_reference_mode("background_text") == "background_text"
    assert normalize_thumbnail_reference_mode("dual_reference") == "dual_reference"
    assert normalize_thumbnail_reference_mode("composite") == "composite"
    assert normalize_thumbnail_reference_mode("unknown") == "composite"


def test_enrich_thumbnail_background_text_includes_exact_text() -> None:
    prompt = enrich_thumbnail_background_text_prompt("Bold red type", "Night Drive")
    assert "Keep its composition" in prompt
    assert '"Night Drive"' in prompt
    assert "Bold red type" in prompt


def test_portrait_thumbnail_prompts_fit_nine_by_sixteen() -> None:
    from platform_api.services.thumbnail_composite import (
        thumbnail_prompt_for_resolution,
    )

    landscape = enrich_thumbnail_background_text_prompt("Bold red type", "Night Drive")
    portrait = enrich_thumbnail_background_text_prompt(
        "Bold red type", "Night Drive", resolution="1080x1920"
    )
    assert "38–42% of the frame width" in landscape
    assert "72–80% of the frame width" in portrait
    assert "38–42% of the frame width" not in portrait
    assert thumbnail_prompt_for_resolution(landscape, "1080x1920") == portrait
    assert thumbnail_prompt_for_resolution(portrait, "1920x1080") == landscape

    landscape_composite = enrich_thumbnail_prompt("Bold track list")
    portrait_composite = enrich_thumbnail_prompt(
        "Bold track list", resolution="1080x1920"
    )
    assert "Text size rules (16:9)" in landscape_composite
    assert "Text size rules (9:16)" in portrait_composite
    assert "72–80% of the frame width" in portrait_composite


def test_preset_16_9_prompt_is_rewritten_for_portrait_jobs() -> None:
    from platform_api.services.image_prompt_resolution import adapt_prompt_for_resolution
    from platform_api.services.thumbnail_composite import (
        enrich_background_prompt,
        enrich_thumbnail_reference_prompt,
    )

    preset = (
        "Create an ultra-realistic cinematic background in 16:9 widescreen format. "
        "MAIN CAR: A glossy black sports car on a neon city street. "
        "Maintain a clean 16:9 widescreen background image. "
        "Use a wide 16:9 frame with balanced negative space. "
        "Professional YouTube music thumbnail, 16:9 aspect ratio. 16:9 widescreen. 1920x1080."
    )
    portrait = adapt_prompt_for_resolution(preset, "1080x1920")
    assert "9:16 vertical portrait format" in portrait
    assert "9:16 vertical portrait background image" in portrait
    assert "tall 9:16 vertical frame" in portrait
    assert "9:16 vertical aspect ratio" in portrait
    assert "9:16 vertical portrait" in portrait
    assert "1080x1920" in portrait
    assert "16:9" not in portrait
    assert "widescreen" not in portrait
    assert "1920x1080" not in portrait
    assert "MAIN CAR: A glossy black sports car on a neon city street." in portrait
    # Landscape prompts are left alone.
    assert adapt_prompt_for_resolution(preset, "1920x1080") == preset

    background = enrich_background_prompt(preset, resolution="1080x1920")
    assert "9:16 vertical portrait" in background
    assert "16:9" not in background
    reference_thumb = enrich_thumbnail_reference_prompt(
        preset, resolution="1080x1920"
    )
    assert "9:16 vertical portrait" in reference_thumb
    assert "Portrait layout (9:16)" in reference_thumb
    assert "16:9" not in reference_thumb


def test_compose_thumbnail_onto_portrait_background(tmp_path) -> None:
    background = tmp_path / "bg9.png"
    Image.new("RGB", (1080, 1920), (20, 40, 120)).save(background)
    overlay = Image.new("RGBA", (1080, 1920), (255, 220, 40, 255))
    overlay_buffer = BytesIO()
    overlay.save(overlay_buffer, format="PNG")
    result = compose_thumbnail_onto_background(
        background_path=str(background),
        overlay_png_bytes=overlay_buffer.getvalue(),
        resolution="1080x1920",
        style_strength=0.8,
    )
    assert Image.open(BytesIO(result)).size == (1080, 1920)


def test_enrich_prompts_add_expected_instructions() -> None:
    background = enrich_background_prompt("Dark city skyline")
    thumbnail = enrich_thumbnail_prompt("Bold track list")
    assert "do not generate any text" in background.lower()
    assert "pure black background" in thumbnail.lower()


def test_build_thumbnail_overlay_input_png_contains_style_box() -> None:
    image = Image.new("RGBA", (200, 100), (255, 220, 40, 255))
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    from pathlib import Path
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        style_path = Path(tmp) / "style.png"
        style_path.write_bytes(buffer.getvalue())
        overlay_input = build_thumbnail_overlay_input_png(str(style_path), "1920x1080", 0.8)
        composed = Image.open(BytesIO(overlay_input)).convert("RGBA")
        assert composed.size == (1920, 1080)


def test_compose_thumbnail_onto_background(tmp_path) -> None:
    background = tmp_path / "bg.png"
    Image.new("RGB", (1920, 1080), (20, 40, 120)).save(background)
    overlay = Image.new("RGBA", (1920, 1080), (255, 220, 40, 255))
    overlay_buffer = BytesIO()
    overlay.save(overlay_buffer, format="PNG")

    result = compose_thumbnail_onto_background(
        background_path=str(background),
        overlay_png_bytes=overlay_buffer.getvalue(),
        resolution="1920x1080",
        style_strength=0.8,
    )
    final = Image.open(BytesIO(result))
    assert final.size == (1920, 1080)

"""Thumbnail composite pipeline (python_app parity, mode B)."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from platform_api.services.image_prompt_resolution import adapt_prompt_for_resolution

THUMBNAIL_COMPOSITE_RULE_LANDSCAPE = (
    "Text size rules (16:9): the rendered text block (including any glow/outer pixels) should be "
    "about 38–42% of the frame width and 18–22% of the frame height, "
    "centered horizontally and positioned slightly above the vertical middle (center Y ≈ 45% of frame height)."
)
THUMBNAIL_COMPOSITE_RULE_PORTRAIT = (
    "Text size rules (9:16): the rendered text block (including any glow/outer pixels) should be "
    "about 72–80% of the frame width and 20–26% of the frame height, "
    "centered horizontally and positioned around the vertical middle (center Y ≈ 45% of frame height), "
    "fully inside the frame with safe margins."
)
THUMBNAIL_BACKGROUND_TEXT_RULE_LANDSCAPE = (
    "The text block should be about 38–42% of the frame width, centered horizontally, and "
    "positioned slightly above the vertical middle (center Y ≈ 45% of frame height)."
)
THUMBNAIL_BACKGROUND_TEXT_RULE_PORTRAIT = (
    "The text block should be about 72–80% of the frame width, centered horizontally, and "
    "positioned around the vertical middle (center Y ≈ 45% of frame height), fully inside the "
    "frame with safe margins."
)
THUMBNAIL_LOCKUP_RULE_LANDSCAPE = (
    "Fit rule (16:9): keep the whole text lockup inside 76% of the frame width and within "
    "the central 60% of the frame height with clear margins."
)
THUMBNAIL_LOCKUP_RULE_PORTRAIT = (
    "Fit rule (9:16): keep the whole text lockup inside 82% of the frame width and within "
    "the central 60% of the frame height with clear margins."
)
THUMBNAIL_REFERENCE_PORTRAIT_RULE = (
    "Portrait layout (9:16): keep the complete text block inside 82% of the frame width and "
    "within the central 60% of the frame height, fully inside the frame with safe margins."
)

THUMBNAIL_COMPOSITE_STYLE_INSTRUCTION = (
    "Generate ONLY typography/text on a pure black background. Do not add cars, scenes, "
    "gradients, textures, frames, or extra graphics. "
    "Use the embedded style reference image (in the corner box) only to match typography/text style. "
    "Keep everything except the text pure black. "
    + THUMBNAIL_COMPOSITE_RULE_LANDSCAPE
)

THUMBNAIL_PROMPT_ONLY_INSTRUCTION = (
    "Generate ONLY typography/text on a pure black background. Do not add cars, scenes, "
    "gradients, textures, frames, or extra graphics. "
    "There is no style reference image — follow the prompt for typography and layout. "
    "Keep everything except the text pure black. "
    + THUMBNAIL_COMPOSITE_RULE_LANDSCAPE
)

from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class ThumbnailTextLockup:
    title: str
    subtitle: str = ""
    subline: str = ""
    placement: str = "top_center"
    alignment: str = "center"
    style_hint: str = ""


def _placement_instruction(placement: str, alignment: str) -> str:
    place = str(placement or "").strip().lower()
    if place == "bottom_center":
        position = "bottom center, above the lower edge"
    elif place == "center":
        position = "centered in the upper middle area"
    else:
        position = "top center, slightly below the top edge"
    align = str(alignment or "").strip().lower()
    if align == "left":
        position += ", left aligned"
    elif align == "right":
        position += ", right aligned"
    else:
        position += ", centered horizontally"
    return position


def _is_portrait_resolution(resolution: str | None) -> bool:
    text = str(resolution or "").strip().lower()
    if "x" not in text:
        return False
    width, height = resolution_wh(text)
    return height > width


def _lockup_fit_rule(resolution: str | None) -> str:
    return (
        THUMBNAIL_LOCKUP_RULE_PORTRAIT
        if _is_portrait_resolution(resolution)
        else THUMBNAIL_LOCKUP_RULE_LANDSCAPE
    )


def enrich_thumbnail_text_lockup(
    prompt: str,
    lockup: ThumbnailTextLockup,
    *,
    resolution: str | None = None,
) -> str:
    """Append a strict three-line text lockup instruction."""
    base = str(prompt or "").strip()
    if resolution:
        base = adapt_prompt_for_resolution(base, resolution)
    title = str(lockup.title or "").strip()
    subtitle = str(lockup.subtitle or "").strip()
    subline = str(lockup.subline or "").strip()
    if not title:
        return enrich_thumbnail_background_text_prompt(
            base, subtitle or subline, resolution=resolution
        )
    lines = [f'Title: "{title}"']
    if subtitle:
        lines.append(f'Subtitle: "{subtitle}"')
    if subline:
        lines.append(f'Subline: "{subline}"')
    style_hint = str(lockup.style_hint or "").strip()
    typography = (
        f"Typography style: {style_hint}."
        if style_hint
        else "Typography style: follow the art direction above."
    )
    instruction = (
        "Use the supplied image as the exact background. Keep its scene, composition, "
        "colors, lighting, objects, and framing unchanged. Do not redraw, recolor, crop, "
        "or move anything.\n\n"
        "Add ONLY the following text, exactly as written and spelled correctly:\n"
        + "\n".join(lines)
        + f"\n\nLayout: {_placement_instruction(lockup.placement, lockup.alignment)}. "
        "The title is the largest line. The subtitle sits directly below at about 60% "
        "of the title size. The subline sits directly below the subtitle at about 40% "
        "of the title size.\n"
        + _lockup_fit_rule(resolution)
        + "\n"
        + typography
        + " No extra words, letters, numbers, logos, watermarks, captions, signage, or "
        "decorations that were not requested."
    )
    if "Add ONLY the following text" in base:
        return base
    if not base:
        return instruction
    return f"{base}\n\n{instruction}".strip()


THUMBNAIL_BACKGROUND_TEXT_INSTRUCTION = (
    "Use the supplied image as the exact background. Keep its composition, colors, lighting, "
    "objects, and framing unchanged. Do not redraw, recolor, crop, or move anything. "
    "Add only the following text, exactly as written and spelled correctly:\n"
    '"<<THUMBNAIL_TEXT>>"\n'
    "Typography style: follow the art direction above. "
    + THUMBNAIL_BACKGROUND_TEXT_RULE_LANDSCAPE
    + " No extra words, letters, logos, watermarks, captions, signage, or decorations that were "
    "not requested."
)

THUMBNAIL_BACKGROUND_TEXT_INSTRUCTION_PORTRAIT = (
    "Use the supplied image as the exact background. Keep its composition, colors, lighting, "
    "objects, and framing unchanged. Do not redraw, recolor, crop, or move anything. "
    "Add only the following text, exactly as written and spelled correctly:\n"
    '"<<THUMBNAIL_TEXT>>"\n'
    "Typography style: follow the art direction above. "
    + THUMBNAIL_BACKGROUND_TEXT_RULE_PORTRAIT
    + " No extra words, letters, logos, watermarks, captions, signage, or decorations that were "
    "not requested."
)

BACKGROUND_NO_TEXT_INSTRUCTION = (
    "Do not generate any text, letters, numbers, typography, logos, watermarks, dates, titles, "
    "labels, stickers, or signage in the background image. No readable characters anywhere."
)

VALID_THUMBNAIL_REFERENCE_MODES = ("composite", "dual_reference", "background_text")


def normalize_thumbnail_reference_mode(value: str | None) -> str:
    mode = str(value or "").strip().lower()
    if not mode:
        return "background_text"
    if mode in {"background_text", "text_on_background", "image_edit", "edit"}:
        return "background_text"
    if mode == "dual_reference":
        return "dual_reference"
    if mode == "composite":
        return "composite"
    return "composite"


def resolution_wh(resolution: str) -> tuple[int, int]:
    text = str(resolution or "").strip()
    if "x" not in text:
        return (1920, 1080)
    width_text, height_text = text.split("x", 1)
    try:
        width = max(1, int(width_text))
        height = max(1, int(height_text))
    except ValueError:
        return (1920, 1080)
    return (width, height)


def to_cover_png_bytes(png_bytes: bytes, resolution: str) -> bytes:
    width, height = resolution_wh(resolution)
    image = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    image_width, image_height = image.size
    if image_width <= 0 or image_height <= 0:
        return png_bytes
    scale = max(float(width) / float(image_width), float(height) / float(image_height))
    resized_width = max(1, int(round(float(image_width) * scale)))
    resized_height = max(1, int(round(float(image_height) * scale)))
    resized = image.resize((resized_width, resized_height), Image.Resampling.LANCZOS)
    x = max(0, int((resized_width - width) / 2))
    y = max(0, int((resized_height - height) / 2))
    cropped = resized.crop((x, y, x + width, y + height))
    output = io.BytesIO()
    cropped.save(output, format="PNG")
    return output.getvalue() or png_bytes


def read_cover_image(file_path: str, resolution: str) -> Image.Image:
    path = str(file_path or "").strip()
    image = Image.open(path).convert("RGBA")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    cover = Image.open(io.BytesIO(to_cover_png_bytes(buffer.getvalue(), resolution))).convert("RGBA")
    return cover


def build_thumbnail_overlay_input_png(
    overlay_path: str,
    resolution: str,
    style_strength: float,
) -> bytes:
    width, height = resolution_wh(resolution)
    base = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    if not overlay_path or not Path(str(overlay_path)).exists():
        output = io.BytesIO()
        base.save(output, format="PNG")
        return output.getvalue()

    overlay = Image.open(str(overlay_path)).convert("RGBA")
    box_width = max(240, int(round(float(width) * 0.34)))
    box_height = max(200, int(round(float(height) * 0.28)))
    margin = max(16, int(round(float(min(width, height)) * 0.02)))
    padding = max(10, int(round(float(min(width, height)) * 0.012)))
    x0 = max(0, width - box_width - margin)
    y0 = max(0, height - box_height - margin)
    alpha = max(0.0, min(1.0, float(style_strength)))

    panel = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    panel_bg = Image.new("RGBA", (box_width, box_height), (0, 0, 0, 180))
    panel.paste(panel_bg, (x0, y0))

    max_width = max(1, box_width - padding * 2)
    max_height = max(1, box_height - padding * 2)
    overlay_copy = overlay.copy()
    overlay_copy.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
    offset_x = x0 + int((box_width - overlay_copy.size[0]) / 2)
    offset_y = y0 + int((box_height - overlay_copy.size[1]) / 2)
    if alpha >= 1.0:
        panel.paste(overlay_copy, (offset_x, offset_y), overlay_copy)
    else:
        alpha_channel = overlay_copy.getchannel("A")
        alpha_channel = alpha_channel.point(lambda value: int(value * alpha))
        overlay_copy.putalpha(alpha_channel)
        panel.paste(overlay_copy, (offset_x, offset_y), overlay_copy)

    composed = Image.alpha_composite(base, panel)
    output = io.BytesIO()
    composed.save(output, format="PNG")
    return output.getvalue()


def chroma_key_black_overlay(png_bytes: bytes, resolution: str) -> Image.Image:
    width, height = resolution_wh(resolution)
    image = Image.open(io.BytesIO(to_cover_png_bytes(png_bytes, resolution))).convert("RGBA")
    pixels = image.load()
    if pixels is None:
        return image
    threshold = 24
    for y_pos in range(height):
        for x_pos in range(width):
            red, green, blue, alpha = pixels[x_pos, y_pos]
            if alpha == 0:
                continue
            if red <= threshold and green <= threshold and blue <= threshold:
                pixels[x_pos, y_pos] = (red, green, blue, 0)
            else:
                pixels[x_pos, y_pos] = (red, green, blue, 255)

    box_width = max(240, int(round(float(width) * 0.34)))
    box_height = max(200, int(round(float(height) * 0.28)))
    margin = max(16, int(round(float(min(width, height)) * 0.02)))
    x0 = max(0, width - box_width - margin)
    y0 = max(0, height - box_height - margin)
    for y_pos in range(y0, min(height, y0 + box_height)):
        for x_pos in range(x0, min(width, x0 + box_width)):
            red, green, blue, _alpha = pixels[x_pos, y_pos]
            pixels[x_pos, y_pos] = (red, green, blue, 0)
    return image


def scale_overlay_center(overlay: Image.Image, scale: float) -> Image.Image:
    factor = float(scale or 1.0)
    if factor >= 0.999:
        return overlay
    width, height = overlay.size
    new_width = max(1, int(round(float(width) * factor)))
    new_height = max(1, int(round(float(height) * factor)))
    resized = overlay.resize((new_width, new_height), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    offset_x = max(0, int((width - new_width) / 2))
    offset_y = max(0, int((height - new_height) / 2))
    canvas.paste(resized, (offset_x, offset_y), resized)
    return canvas


def compose_thumbnail_onto_background(
    *,
    background_path: str,
    overlay_png_bytes: bytes,
    resolution: str,
    style_strength: float,
) -> bytes:
    background_cover = read_cover_image(background_path, resolution)
    overlay = chroma_key_black_overlay(overlay_png_bytes, resolution)
    overlay = scale_overlay_center(overlay, 0.91)
    final = Image.alpha_composite(background_cover, overlay)
    output = io.BytesIO()
    final.save(output, format="PNG")
    return output.getvalue()


def enrich_thumbnail_prompt(
    prompt: str,
    *,
    prompt_only: bool = False,
    resolution: str | None = None,
) -> str:
    portrait = _is_portrait_resolution(resolution)
    if portrait:
        picture_rule = (
            "There is no style reference image — follow the prompt for typography and layout. "
            if prompt_only
            else "Use the embedded style reference image (in the corner box) only to match typography/text style. "
        )
        instruction = (
            "Generate ONLY typography/text on a pure black background. Do not add cars, scenes, "
            "gradients, textures, frames, or extra graphics. "
            + picture_rule
            + "Keep everything except the text pure black. "
            + THUMBNAIL_COMPOSITE_RULE_PORTRAIT
        )
    else:
        instruction = (
            THUMBNAIL_PROMPT_ONLY_INSTRUCTION
            if prompt_only
            else THUMBNAIL_COMPOSITE_STYLE_INSTRUCTION
        )
    base = str(prompt or "").strip()
    if resolution:
        base = adapt_prompt_for_resolution(base, resolution)
    if instruction in base:
        return base
    if not base:
        return instruction
    return f"{base}\n\n{instruction}".strip()


def enrich_thumbnail_background_text_prompt(
    prompt: str,
    text: str,
    *,
    resolution: str | None = None,
) -> str:
    """Append the image-edit instruction with the exact thumbnail text."""
    base = str(prompt or "").strip()
    if resolution:
        base = adapt_prompt_for_resolution(base, resolution)
    display_text = str(text or "").strip() or "NEW MUSIC"
    template = (
        THUMBNAIL_BACKGROUND_TEXT_INSTRUCTION_PORTRAIT
        if _is_portrait_resolution(resolution)
        else THUMBNAIL_BACKGROUND_TEXT_INSTRUCTION
    )
    instruction = template.replace(
        "<<THUMBNAIL_TEXT>>",
        display_text.replace('"', "'"),
    )
    if "Use the supplied image as the exact background." in base:
        return base
    if not base:
        return instruction
    return f"{base}\n\n{instruction}".strip()


THUMBNAIL_REFERENCE_INSTRUCTION = (
    "Use the supplied image as the exact background. Keep its scene, composition, colors, "
    "lighting, objects, and framing unchanged. Do not redraw, recolor, crop, or move anything.\n\n"
    "Apply only the typography/text described in the prompt above, exactly as written and "
    "spelled correctly. Do not add extra words, letters, numbers, logos, watermarks, captions, "
    "signage, or decorations that were not requested."
)


def enrich_thumbnail_reference_prompt(
    prompt: str,
    *,
    resolution: str | None = None,
) -> str:
    """Force a legacy thumbnail prompt to edit the supplied background image.

    Legacy admin thumbnail prompts describe a complete thumbnail design. When
    used with a generated background, they must not be allowed to replace that
    background with a different scene.
    """
    base = str(prompt or "").strip()
    if resolution:
        base = adapt_prompt_for_resolution(base, resolution)
    instruction = THUMBNAIL_REFERENCE_INSTRUCTION
    if _is_portrait_resolution(resolution):
        instruction = f"{instruction}\n{THUMBNAIL_REFERENCE_PORTRAIT_RULE}"
    if "Use the supplied image as the exact background." in base:
        if (
            _is_portrait_resolution(resolution)
            and THUMBNAIL_REFERENCE_PORTRAIT_RULE not in base
        ):
            return f"{base}\n\n{THUMBNAIL_REFERENCE_PORTRAIT_RULE}".strip()
        return base
    if not base:
        return instruction
    return f"{base}\n\n{instruction}".strip()


def thumbnail_prompt_for_resolution(prompt: str, resolution: str | None) -> str:
    """Return the same thumbnail prompt with aspect-specific text-fit rules.

    Used to clone an existing 16:9 thumbnail prompt for the 9:16 reel without
    changing its design, text, or typography intent.
    """
    text = str(prompt or "")
    portrait = _is_portrait_resolution(resolution)
    rule_pairs = (
        (THUMBNAIL_BACKGROUND_TEXT_RULE_LANDSCAPE, THUMBNAIL_BACKGROUND_TEXT_RULE_PORTRAIT),
        (THUMBNAIL_COMPOSITE_RULE_LANDSCAPE, THUMBNAIL_COMPOSITE_RULE_PORTRAIT),
        (THUMBNAIL_LOCKUP_RULE_LANDSCAPE, THUMBNAIL_LOCKUP_RULE_PORTRAIT),
    )
    if portrait:
        for landscape, portrait_rule in rule_pairs:
            text = text.replace(landscape, portrait_rule)
        has_portrait_rule = any(
            rule in text
            for rule in (
                THUMBNAIL_BACKGROUND_TEXT_RULE_PORTRAIT,
                THUMBNAIL_COMPOSITE_RULE_PORTRAIT,
                THUMBNAIL_LOCKUP_RULE_PORTRAIT,
                THUMBNAIL_REFERENCE_PORTRAIT_RULE,
            )
        )
        if not has_portrait_rule:
            text = f"{text.rstrip()}\n\n{THUMBNAIL_REFERENCE_PORTRAIT_RULE}".strip()
    else:
        for landscape, portrait_rule in rule_pairs:
            text = text.replace(portrait_rule, landscape)
        text = text.replace(f"\n\n{THUMBNAIL_REFERENCE_PORTRAIT_RULE}", "")
    return adapt_prompt_for_resolution(text, resolution)


def enrich_background_prompt(prompt: str, *, resolution: str | None = None) -> str:
    base = str(prompt or "").strip()
    if resolution:
        base = adapt_prompt_for_resolution(base, resolution)
    if BACKGROUND_NO_TEXT_INSTRUCTION in base:
        return base
    if not base:
        return BACKGROUND_NO_TEXT_INSTRUCTION
    return f"{base}\n\n{BACKGROUND_NO_TEXT_INSTRUCTION}".strip()

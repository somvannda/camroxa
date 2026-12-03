"""Curated composition recipes.

The design model used to invent layout, spectrum geometry, effect chains and
parameter values on every run. That produced valid but inconsistent output.
A recipe fixes the structural decisions that must look good, while the model
still chooses the subject, palette and copy:

- hero placement (or none)
- spectrum type / draw / bands / mirror / rect
- a short, bounded effect chain

The model only returns a recipe id; ``apply_recipe`` snaps the design to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from platform_api.ai.studio.agents.design import CompositionDesign


@dataclass(frozen=True, slots=True)
class SpectrumRecipe:
    type: str
    draw: str
    bands: int
    mirror: bool
    rect: tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Recipe:
    id: str
    name: str
    description: str
    hero: tuple[float, float, float, float] | None
    spectrum: SpectrumRecipe
    effects: tuple[str, ...]

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "hero": self.hero,
            "spectrum": {
                "type": self.spectrum.type,
                "draw": self.spectrum.draw,
                "bands": self.spectrum.bands,
                "mirror": self.spectrum.mirror,
                "rect": self.spectrum.rect,
            },
            "effects": list(self.effects),
        }


RECIPES: dict[str, Recipe] = {
    "hero_center_ring": Recipe(
        id="hero_center_ring",
        name="Hero centre ring",
        description=(
            "Full-bleed environment, subject centred in the lower half, large "
            "circular spectrum behind it. The default for car/product prompts."
        ),
        hero=(0.17, 0.38, 0.66, 0.50),
        spectrum=SpectrumRecipe(
            type="Circle",
            draw="Line",
            bands=128,
            mirror=True,
            rect=(0.11, 0.05, 0.78, 0.78),
        ),
        effects=("Color correction", "Vignette", "Glow"),
    ),
    "hero_left_ring_right": Recipe(
        id="hero_left_ring_right",
        name="Hero left, ring right",
        description=(
            "Subject in the left third, circular spectrum in the right third. "
            "Use when the subject is tall or has a strong side profile."
        ),
        hero=(0.04, 0.30, 0.52, 0.52),
        spectrum=SpectrumRecipe(
            type="Circle",
            draw="Line",
            bands=96,
            mirror=True,
            rect=(0.52, 0.22, 0.44, 0.44),
        ),
        effects=("Color correction", "Glow", "Vignette"),
    ),
    "full_bleed_environment": Recipe(
        id="full_bleed_environment",
        name="Full-bleed environment",
        description=(
            "The environment dominates the frame with a compact centred "
            "spectrum. Use for city/landscape prompts without a hero cutout."
        ),
        hero=None,
        spectrum=SpectrumRecipe(
            type="Circle",
            draw="Line",
            bands=128,
            mirror=True,
            rect=(0.30, 0.32, 0.40, 0.40),
        ),
        effects=("Color correction", "Vignette", "Glow"),
    ),
    "split_stage": Recipe(
        id="split_stage",
        name="Split stage",
        description=(
            "Wide mirrored bars occupy the upper stage, subject sits in the "
            "lower half. Use for EDM/festival prompts."
        ),
        hero=(0.12, 0.46, 0.76, 0.48),
        spectrum=SpectrumRecipe(
            type="Bars",
            draw="Line",
            bands=64,
            mirror=False,
            rect=(0.08, 0.10, 0.84, 0.34),
        ),
        effects=("Color correction", "Vignette", "Glow"),
    ),
    "minimal_ring": Recipe(
        id="minimal_ring",
        name="Minimal ring",
        description=(
            "Restrained single-subject composition with a compact ring and a "
            "light grade. Use for minimal/product prompts."
        ),
        hero=(0.30, 0.34, 0.40, 0.40),
        spectrum=SpectrumRecipe(
            type="Circle",
            draw="Line",
            bands=96,
            mirror=True,
            rect=(0.22, 0.18, 0.56, 0.56),
        ),
        effects=("Color correction", "Vignette"),
    ),
    "portrait_hero": Recipe(
        id="portrait_hero",
        name="Portrait hero",
        description=(
            "Tall subject centred with a large ring behind it, leaving the top "
            "and bottom for titles. Use for 9:16 or character prompts."
        ),
        hero=(0.18, 0.32, 0.64, 0.52),
        spectrum=SpectrumRecipe(
            type="Circle",
            draw="Line",
            bands=128,
            mirror=True,
            rect=(0.15, 0.06, 0.70, 0.70),
        ),
        effects=("Color correction", "Vignette", "Glow"),
    ),
}

DEFAULT_RECIPE_ID = "hero_center_ring"
MIN_BANDS = 32
MAX_BANDS = 256


def recipe_payload() -> list[dict[str, Any]]:
    """Compact catalogue for the design prompt."""
    return [recipe.payload() for recipe in RECIPES.values()]


def resolve_recipe(recipe_id: str | None) -> Recipe | None:
    if not recipe_id or not str(recipe_id).strip():
        return None
    key = str(recipe_id).strip().lower()
    return RECIPES.get(key, RECIPES[DEFAULT_RECIPE_ID])


def _rect(values: tuple[float, float, float, float]) -> Any:
    from platform_api.ai.studio.agents.design import NormalizedRect

    x, y, width, height = values
    return NormalizedRect(x=x, y=y, width=width, height=height)


def _rgb(value: str) -> tuple[int, int, int] | None:
    text = str(value or "").strip().lstrip("#")
    if len(text) != 6:
        return None
    try:
        return tuple(int(text[index : index + 2], 16) for index in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return None


def _is_accent(value: str) -> bool:
    rgb = _rgb(value)
    if rgb is None:
        return False
    red, green, blue = (channel / 255 for channel in rgb)
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return 0.12 <= luminance <= 0.92


def _accent_score(color: str) -> int:
    rgb = _rgb(color)
    if rgb is None:
        return 0
    red, green, blue = rgb
    return red + blue - 2 * green


def _accent_colors(design: "CompositionDesign") -> list[str]:
    accents = [color for color in design.palette if _is_accent(color)]
    # Put magenta/violet ahead of cyan/blue: generated visualizer backgrounds
    # are usually cyan-heavy, and a cyan ring disappears into them.
    accents.sort(key=_accent_score, reverse=True)
    return accents[:2] or ["#FF2BD6", "#00E5FF"]


def apply_recipe(design: "CompositionDesign") -> "CompositionDesign":
    """Snap a design to its recipe. No recipe id means legacy behaviour."""
    recipe = resolve_recipe(getattr(design, "recipe", None))
    if recipe is None:
        return design

    from platform_api.ai.studio.agents.design import SpectrumDesign

    design.recipe = recipe.id

    for layer in design.layers:
        if layer.role == "background":
            layer.rect = _rect((0.0, 0.0, 1.0, 1.0))
        elif layer.role == "hero" and recipe.hero is not None:
            layer.rect = _rect(recipe.hero)

    spectrum = design.spectrum
    if spectrum is None:
        design.spectrum = SpectrumDesign(
            type=recipe.spectrum.type,
            rect=_rect(recipe.spectrum.rect),
            bands=recipe.spectrum.bands,
            colors=_accent_colors(design),
            mirror=recipe.spectrum.mirror,
            draw=recipe.spectrum.draw,
        )
    else:
        spectrum.type = recipe.spectrum.type
        spectrum.draw = recipe.spectrum.draw
        spectrum.rect = _rect(recipe.spectrum.rect)
        spectrum.bands = max(MIN_BANDS, min(MAX_BANDS, recipe.spectrum.bands))
        spectrum.mirror = recipe.spectrum.mirror
        spectrum.colors = _accent_colors(design)

    design.effects = list(recipe.effects)
    note = f"Recipe: {recipe.id}"
    if note not in design.notes:
        design.notes.append(note)
    return design

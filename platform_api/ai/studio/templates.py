"""Nearest-template retrieval for reference reconstruction.

No embedding provider is required: a small curated template catalogue is scored
against the vision analysis with deterministic keyword, spectrum, effect and
palette signals. The interface is intentionally narrow so an embeddings backend
can replace the scorer later without touching the orchestrator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol

from platform_api.ai.studio.agents.reference import ReferenceAnalysis

MIN_SCORE = 4.0


@dataclass(frozen=True, slots=True)
class TemplateCandidate:
    id: str
    name: str
    description: str
    tags: tuple[str, ...]
    spectrum_type: str | None
    layout: str
    palette: tuple[str, ...] = ()
    effects: tuple[str, ...] = ()
    layer_kinds: tuple[str, ...] = ()


TEMPLATES: tuple[TemplateCandidate, ...] = (
    TemplateCandidate(
        id="circular-bass",
        name="Circular bass ring",
        description="Centred circular spectrum over a dark hero with a lower-third title.",
        tags=("circle", "ring", "centred", "bass", "hero", "title", "dark"),
        spectrum_type="Circle",
        layout="centred-hero",
        palette=("#8B5CF6", "#06B6D4"),
        effects=("Bloom", "Glow"),
        layer_kinds=("background", "hero", "spectrum", "text"),
    ),
    TemplateCandidate(
        id="wide-bars",
        name="Wide mirrored bars",
        description="Full-width mirrored spectrum along the bottom with a stacked hero.",
        tags=("bars", "wide", "mirrored", "bottom", "spectrum", "edm"),
        spectrum_type="Bars",
        layout="bottom-spectrum",
        palette=("#F72585", "#8B5CF6"),
        effects=("Bloom", "Glitch", "Chromatic aberration"),
        layer_kinds=("background", "hero", "spectrum"),
    ),
    TemplateCandidate(
        id="minimal-type",
        name="Minimal typographic",
        description="Large artist typography with a small spectrum accent.",
        tags=("minimal", "text", "typography", "title", "clean", "sans"),
        spectrum_type="Circle",
        layout="typographic",
        palette=("#ffffff", "#05070d"),
        effects=("Vignette",),
        layer_kinds=("background", "text", "spectrum"),
    ),
    TemplateCandidate(
        id="particle-stage",
        name="Particle stage",
        description="Particles and sparks around a centred performer or hero.",
        tags=("particles", "sparks", "stage", "glow", "hero", "energy"),
        spectrum_type="Bars",
        layout="layered-stage",
        palette=("#F72585", "#06B6D4"),
        effects=("Bloom", "Glow", "Trail"),
        layer_kinds=("background", "hero", "particle", "spectrum"),
    ),
    TemplateCandidate(
        id="retro-grid",
        name="Retro grid horizon",
        description="Neon horizon grid under a wide sky and centred title.",
        tags=("retro", "grid", "neon", "horizon", "synthwave", "sunset"),
        spectrum_type="Bars",
        layout="horizon-grid",
        palette=("#ff6ec7", "#00e5ff"),
        effects=("Glow", "VHS", "Scanlines"),
        layer_kinds=("background", "text", "spectrum"),
    ),
)


class TemplateRetriever(Protocol):
    def retrieve(self, analysis: ReferenceAnalysis) -> "TemplateMatch | None": ...


@dataclass(slots=True)
class TemplateMatch:
    template: TemplateCandidate
    score: float
    matched_tags: list[str] = field(default_factory=list)


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in "".join(
            character.lower() if character.isalnum() else " " for character in value
        ).split()
        if len(token) > 2
    }


def _analysis_text(analysis: ReferenceAnalysis) -> str:
    parts = [
        analysis.summary,
        analysis.background,
        analysis.layout,
        analysis.typography,
        analysis.spectrum_type or "",
        *analysis.effects,
        *(layer.name for layer in analysis.layers),
        *(layer.description for layer in analysis.layers),
        *(layer.text or "" for layer in analysis.layers),
    ]
    return " ".join(parts)


def _palette_similarity(
    first: Iterable[str],
    second: Iterable[str],
) -> int:
    first_set = {color.lower() for color in first if color}
    second_set = {color.lower() for color in second if color}
    return len(first_set & second_set)


def score_template(
    analysis: ReferenceAnalysis,
    template: TemplateCandidate,
) -> TemplateMatch:
    score = 0.0
    matched_tags: list[str] = []
    if analysis.spectrum_type and template.spectrum_type:
        if analysis.spectrum_type.casefold() == template.spectrum_type.casefold():
            score += 5.0
        else:
            score -= 1.0

    analysis_tags = _tokens(_analysis_text(analysis))
    for tag in template.tags:
        if tag.casefold() in analysis_tags:
            score += 1.0
            matched_tags.append(tag)

    effect_names = {effect.casefold() for effect in analysis.effects}
    for effect in template.effects:
        if effect.casefold() in effect_names:
            score += 2.0

    kinds = {layer.kind.casefold() for layer in analysis.layers}
    for kind in template.layer_kinds:
        if kind.casefold() in kinds:
            score += 1.5

    score += 0.75 * _palette_similarity(analysis.palette, template.palette)
    return TemplateMatch(template=template, score=round(score, 3), matched_tags=matched_tags)


def retrieve_template(
    analysis: ReferenceAnalysis,
    *,
    templates: Iterable[TemplateCandidate] = TEMPLATES,
    min_score: float = MIN_SCORE,
) -> TemplateMatch | None:
    best: TemplateMatch | None = None
    for template in templates:
        match = score_template(analysis, template)
        if best is None or match.score > best.score:
            best = match
    if best is None or best.score < min_score:
        return None
    return best


def template_context(match: TemplateMatch) -> dict[str, Any]:
    template = match.template
    return {
        "id": template.id,
        "name": template.name,
        "description": template.description,
        "spectrumType": template.spectrum_type,
        "layout": template.layout,
        "palette": list(template.palette),
        "effects": list(template.effects),
        "layerKinds": list(template.layer_kinds),
        "score": match.score,
        "matchedTags": match.matched_tags,
    }

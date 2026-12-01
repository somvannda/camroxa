"""Audio analyser presets and command builder.

Four presets cover the useful automation bands. Ranges follow common mixing
splits and stay below the analyzer's Nyquist limit:

- Bass: 20–250 Hz (kick, sub, bassline)
- Mid: 250–2000 Hz (vocals, snare body, leads)
- Treble: 2000–8000 Hz (hi-hats, air, cymbals)
- Overall: 20–16000 Hz (broad energy for whole-frame reactions)

The editor analyzer is a filter bank; `log` scaling keeps low bands readable.
Only the bass analyzer is bound to the spectrum node by default.
"""

from __future__ import annotations

from dataclasses import dataclass

from platform_api.ai.studio.agents.design import CompositionDesign
from platform_api.ai.studio.models import AiStudioPlan, AiStudioPlanStage
from platform_api.exceptions import ValidationError

ANALYSER_STAGE = "analysers"
SPECTRUM_NODE_REF = "spectrum-node"


@dataclass(frozen=True, slots=True)
class AnalyzerPreset:
    key: str
    name: str
    low_hz: int
    high_hz: int
    sample_out_count: int = 64
    provider: str = "filter bank"
    frequency_scale: str = "log"
    bind_spectrum: bool = False

    @property
    def frequency_range(self) -> list[int]:
        return [self.low_hz, self.high_hz]


ANALYZER_PRESETS: tuple[AnalyzerPreset, ...] = (
    AnalyzerPreset("bass", "AI Bass", 20, 250, bind_spectrum=True),
    AnalyzerPreset("mid", "AI Mid", 250, 2_000),
    AnalyzerPreset("treble", "AI Treble", 2_000, 8_000),
    AnalyzerPreset("overall", "AI Overall", 20, 16_000, sample_out_count=32),
)

_BY_KEY = {preset.key: preset for preset in ANALYZER_PRESETS}


def analyzer_preset(key: str) -> AnalyzerPreset:
    try:
        return _BY_KEY[key]
    except KeyError as error:
        raise ValidationError(
            f"Unknown analyzer preset: {key}",
            details={"key": key},
        ) from error


def _stage(plan: AiStudioPlan) -> AiStudioPlanStage:
    for stage in plan.stages:
        if stage.id == ANALYSER_STAGE:
            return stage
    raise ValidationError("Composition plan is missing the analysers stage.")


def attach_analyser_commands(
    plan: AiStudioPlan,
    design: CompositionDesign,
) -> AiStudioPlan:
    if not design.audio_reactive or design.spectrum is None:
        return plan
    stage = _stage(plan)
    if stage.commands:
        return plan

    for preset in ANALYZER_PRESETS:
        command = {
            "id": f"analyzer-{preset.key}:create",
            "op": "analyzer.create",
            "ref": f"analyzer-{preset.key}",
            "name": preset.name,
            "settings": {
                "frequencyRange": preset.frequency_range,
                "sampleOutCount": preset.sample_out_count,
                "sampleProvider": preset.provider,
                "frequencyScale": preset.frequency_scale,
            },
        }
        if preset.bind_spectrum:
            command["bind"] = [SPECTRUM_NODE_REF]
        stage.commands.append(command)
    return plan

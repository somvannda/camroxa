"""Native composition command builders."""

from platform_api.ai.studio.builders.analysers import attach_analyser_commands
from platform_api.ai.studio.builders.automations import attach_automation_commands
from platform_api.ai.studio.builders.effects import attach_effect_commands
from platform_api.ai.studio.builders.layers import attach_layer_commands
from platform_api.ai.studio.builders.motion import attach_motion_commands
from platform_api.ai.studio.builders.spectrum import attach_spectrum_commands

__all__ = [
    "attach_analyser_commands",
    "attach_automation_commands",
    "attach_effect_commands",
    "attach_layer_commands",
    "attach_motion_commands",
    "attach_spectrum_commands",
]

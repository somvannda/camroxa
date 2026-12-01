"""AI Studio domain errors."""

from __future__ import annotations

from platform_api.exceptions import PlatformAPIError


class AiStudioNotImplementedError(PlatformAPIError):
    status_code = 501
    error_code = "AI_STUDIO_NOT_IMPLEMENTED"

    def __init__(self, message: str = "This AI Studio operation is not wired yet.") -> None:
        super().__init__(message)

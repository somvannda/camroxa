"""Design QA: validate the plan and let the model repair its own mistakes.

The loop is deliberately bounded. The editor stays the final authority; this
module only gives the design agent a small number of chances to fix issues that
the server can already detect (unsupported kinds, broken refs, bad geometry).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from platform_api.ai.studio.agents.design import (
    CompositionDesign,
    design_composition,
)
from platform_api.ai.studio.agents.prompt import CreativeBrief, TextGatewayProtocol
from platform_api.ai.studio.models import (
    AiStudioMode,
    AiStudioPlan,
    AiStudioValidationIssue,
)
from platform_api.ai.studio.planner import build_plan
from platform_api.ai.studio.limits import StudioLimits
from platform_api.exceptions import ExternalServiceError, ValidationError

DEFAULT_MAX_ATTEMPTS = 3


def _errors(plan: AiStudioPlan) -> list[AiStudioValidationIssue]:
    return [issue for issue in plan.validation.issues if issue.severity == "error"]


def _issue_payload(issues: list[AiStudioValidationIssue]) -> list[dict[str, Any]]:
    return [issue.model_dump(by_alias=True) for issue in issues]


def _repair_context(
    base: dict[str, Any] | None,
    *,
    attempt: int,
    issues: list[dict[str, Any]],
) -> dict[str, Any]:
    context = dict(base or {})
    context["repair"] = {
        "attempt": attempt,
        "instructions": (
            "The previous blueprint failed server validation. Return a complete, "
            "corrected JSON design. Keep the creative intent, fix every listed "
            "issue, and use only node kinds and spectrum types from CAPABILITIES."
        ),
        "issues": issues,
    }
    return context


async def design_with_qa(
    *,
    session_id: UUID,
    intent: AiStudioMode,
    brief: CreativeBrief,
    capabilities: dict[str, Any],
    gateway: TextGatewayProtocol,
    options: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
    provider: str | None = None,
    model: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    limits: StudioLimits | None = None,
    audio: dict[str, Any] | None = None,
    composition: dict[str, Any] | None = None,
    performance: dict[str, Any] | None = None,
) -> tuple[CompositionDesign, AiStudioPlan]:
    """Design a composition, repairing validation failures up to `max_attempts`."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    repair_issues: list[dict[str, Any]] = []
    last_error: Exception | None = None
    last_plan: AiStudioPlan | None = None

    for attempt in range(1, max_attempts + 1):
        request_context = (
            _repair_context(context, attempt=attempt - 1, issues=repair_issues)
            if repair_issues
            else (dict(context) if context else {})
        )
        try:
            design = await design_composition(
                brief=brief,
                capabilities=capabilities,
                gateway=gateway,
                options=options,
                context=request_context,
                provider=provider,
                model=model,
                mode=intent.value,
            )
            plan = build_plan(
                session_id=session_id,
                intent=intent,
                brief=brief,
                design=design,
                capabilities=capabilities,
                limits=limits,
                options=options,
                audio=audio,
                composition=composition,
                performance=performance,
            )
        except (ExternalServiceError, ValidationError) as error:
            if (
                isinstance(error, ValidationError)
                and isinstance(error.details, dict)
                and error.details.get("violations")
            ):
                raise
            last_error = error
            repair_issues = [
                {
                    "code": getattr(error, "code", "AGENT_OUTPUT"),
                    "severity": "error",
                    "message": getattr(error, "message", str(error)),
                }
            ]
            continue

        if plan.validation.ok:
            return design, plan

        last_plan = plan
        last_error = None
        repair_issues = _issue_payload(_errors(plan))

    details: dict[str, Any] = {
        "attempts": max_attempts,
        "issues": repair_issues,
    }
    if last_plan is not None:
        details["planId"] = last_plan.plan_id
    raise ValidationError(
        "The composition design did not pass validation after retries.",
        details=details,
    ) from last_error

"""AI Studio full regression suite.

Runs every gate the feature depends on and prints a single pass/fail summary.
Usage (from the repository root):

    python scripts/ai_studio_regression.py
    python scripts/ai_studio_regression.py --skip-ui --skip-build

The script is intentionally dependency-light: pytest/ruff/npm/Node are expected
on PATH, matching the local development setup.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop-electron"
PLATFORM = ROOT / "platform_api"


class Step:
    def __init__(self, name: str, command: list[str], cwd: Path) -> None:
        self.name = name
        self.command = command
        self.cwd = cwd


def _python() -> str:
    return sys.executable


def build_steps(*, skip_ui: bool, skip_build: bool) -> list[Step]:
    npm = shutil.which("npm") or "npm"
    node = shutil.which("node") or "node"
    steps = [
        Step(
            "backend AI Studio tests",
            [
                _python(),
                "-m",
                "pytest",
                "tests",
                "-q",
                "-p",
                "no:warnings",
                "-k",
                "ai_studio",
            ],
            PLATFORM,
        ),
        Step(
            "backend ruff",
            [
                _python(),
                "-m",
                "ruff",
                "check",
                "platform_api/ai/studio",
                "platform_api/ai/providers/vision",
                "platform_api/ai/providers/image",
                "platform_api/routers/ai_studio.py",
            ],
            ROOT,
        ),
        Step("desktop unit + AI tests", [npm, "test"], DESKTOP),
        Step("desktop typecheck", [npm, "run", "typecheck"], DESKTOP),
        Step(
            "vendored editor parity",
            [node, "scripts/sync-vizzy.mjs", "--check"],
            DESKTOP,
        ),
        Step(
            "vizzy parity checker",
            [node, "scripts/check-vizzy-parity.mjs"],
            DESKTOP,
        ),
        Step(
            "alembic heads",
            [_python(), "-m", "alembic", "heads"],
            PLATFORM,
        ),
        Step("git diff --check", ["git", "diff", "--check"], ROOT),
    ]
    if not skip_build:
        steps.insert(5, Step("vizzy build", [npm, "run", "vizzy:build"], DESKTOP))
    if not skip_ui:
        steps.insert(6, Step("editor UI E2E", [npm, "run", "test:ui"], DESKTOP))
    return steps


def run_step(step: Step, timeout: int) -> tuple[bool, str]:
    print(f"\n=== {step.name} ===", flush=True)
    try:
        result = subprocess.run(
            step.command,
            cwd=step.cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    tail = "\n".join(
        (result.stdout + result.stderr).strip().splitlines()[-25:]
    )
    if result.returncode == 0:
        print("PASS", flush=True)
        return True, tail
    print("FAIL", flush=True)
    if tail:
        print(tail, flush=True)
    return False, tail


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-ui", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--timeout", type=int, default=1800)
    args = parser.parse_args()

    steps = build_steps(skip_ui=args.skip_ui, skip_build=args.skip_build)
    failures: list[str] = []
    for step in steps:
        ok, _ = run_step(step, args.timeout)
        if not ok:
            failures.append(step.name)

    print("\n=== AI Studio regression summary ===")
    for step in steps:
        mark = "FAIL" if step.name in failures else "PASS"
        print(f"{mark}  {step.name}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

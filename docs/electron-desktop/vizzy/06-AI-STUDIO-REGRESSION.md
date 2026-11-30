# AI Studio — Regression Suite

Run everything from the repository root:

```powershell
python scripts/ai_studio_regression.py
```

Useful flags while iterating:

```powershell
python scripts/ai_studio_regression.py --skip-ui --skip-build
python scripts/ai_studio_regression.py --timeout 2400
```

The script prints one PASS/FAIL line per gate and exits non-zero on the first
failing summary.

## Gates

| Gate | Command | What it proves |
|---|---|---|
| Backend AI Studio | `pytest tests -k ai_studio` | agents, planner, incremental edits, assets, usage, limits, routers, scenarios |
| Backend lint | `ruff check platform_api/ai/studio …` | no new lint debt in AI code |
| Desktop unit + AI | `npm test` | command API, transactions, validation, semantic snapshot, scenarios |
| Desktop typecheck | `npm run typecheck` | host/IPC/preload types |
| Vendored parity | `node scripts/sync-vizzy.mjs --check` | `src/ai` stays Camxora-owned and vendored bytes are unchanged |
| Vizzy build | `npm run vizzy:build` | editor bundle compiles |
| Editor UI E2E | `npm run test:ui` | layout, live stages, references, audio, assets, save/reopen, disclosure |
| Parity checker | `node scripts/check-vizzy-parity.mjs` | decompiled effects/analyzers/renderers still match |
| Alembic heads | `python -m alembic heads` | DB migrations are linear |
| Whitespace | `git diff --check` | no trailing whitespace/conflict markers |

## Prerequisites

- Python with the `platform_api` dependencies installed (`pytest`, `ruff`, `alembic`).
- `desktop-electron/node_modules` and `desktop-electron/vizzy/node_modules`.
- Chrome/Chromium for `test:ui`; set `CAMXORA_CHROME_PATH` if it is not in a
  standard location.
- The Rea reference checkout at `G:/Developments/Rea/editor` for the parity and
  sync checks.

## Expected counts (current branch)

- Backend AI Studio: 184 tests.
- Desktop unit: 457 tests; desktop AI: 40 tests.
- Fixtures under `platform_api/tests/fixtures/ai_studio/`:
  - `scenario-basic.stages.json`
  - `scenario-edm.stages.json`
  - `scenario-conversational.stages.json`
  - `scenario-reference.stages.json`

## Regenerating golden fixtures

After an intentional planner change:

```powershell
$env:AI_STUDIO_WRITE_FIXTURES="1"
python -m pytest platform_api/tests/test_ai_studio_scenarios.py `
  platform_api/tests/test_ai_studio_conversational.py `
  platform_api/tests/test_ai_studio_reference_scenario.py -q
$env:AI_STUDIO_WRITE_FIXTURES=$null
```

Commit the regenerated JSON together with the planner change. Never hand-edit a
fixture.

## Not covered here

- `tests/e2e/vizzy-ai.mjs` (Electron shell + protocol) needs a built desktop app
  and the Electron binary; run `npm run build` and the full `test:e2e` chain.
- Real provider calls are not part of the suite; every agent test uses a fake
  gateway and the fixtures record planner output, not model output.

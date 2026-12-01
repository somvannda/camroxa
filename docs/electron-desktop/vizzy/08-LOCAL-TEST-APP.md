# Run the AI Visualizer Studio app locally

The desktop app is built from `desktop-electron/`. The AI features need
`platform_api`, a Postgres database, and provider keys.

## 1. Build

```powershell
cd desktop-electron
npm install
npm run build
npm run vizzy:build
```

## 2. Launch

### UI preview only (no backend)

```powershell
pwsh -File scripts/dev/ai-studio-app.ps1 -DevUI -SkipApi
```

This opens the editor with the sign-in gate bypassed. You can inspect the AI
panel, layout and editor, but AI requests have no auth token and no backend.

### Local backend + real AI

Prerequisites:

- `platform_api` can start: `python -m uvicorn platform_api.main:app --port 8100`
- Postgres reachable (migrations through `217` run automatically on startup)
- Provider key pool configured, including `PLATFORM_ENCRYPTION_MASTER_KEY`
- At least one text key (DeepSeek/OpenAI), an image key (FAL/SLAI) if you want
  generated assets, and an OpenAI key for reference-image vision

```powershell
pwsh -File scripts/dev/ai-studio-app.ps1
```

The script:

1. starts `platform_api` if port 8100 is not already serving `/health`,
2. waits for health,
3. launches the built desktop app against `http://127.0.0.1:8100/api/v1`,
4. stops the API on exit if it started it.

Sign in with a local platform account, open **Vizzy** from the left rail, and use
the **AI Studio** panel.

## 3. First test prompts

- `Build a cyberpunk visualizer with a black supercar, a circular bass spectrum and a lower-third title.`
- `Make the spectrum pink and larger.`
- Select the spectrum first and try `Make it pink` — the scope chip should show
  the selected item.
- Attach a screenshot with **Attach reference** and ask `Rebuild this screenshot.`
  Look for the amber approximation banner.

## 4. What needs configuration

| Symptom | Missing |
|---|---|
| Sign-in fails | backend not running / wrong API URL |
| `task.failed` provider error | key pool / encryption master key |
| Assets never ready | image provider key (FAL/SLAI) |
| Reference analysis fails | OpenAI vision key |
| AI build returns 401 | signed out; do not use `-DevUI` for real AI |

## Notes

- `-DevUI` relies on the renderer-only dev session and is for visual review.
- The app defaults to `http://127.0.0.1:8000/api/v1` when run unpackaged; the
  launcher overrides it to port 8100.
- No production deploy is performed by this workflow.

# AI Visualizer Studio — Operator Guide

This is the runbook for the AI layer that sits on top of the Vizzy editor.
It covers configuration, cost control, the database, monitoring and the failure
paths an operator is likely to see.

Design and delivery status live in
[`05-AI-VISUALIZER-STUDIO.md`](./05-AI-VISUALIZER-STUDIO.md).
Regression steps live in [`06-AI-STUDIO-REGRESSION.md`](./06-AI-STUDIO-REGRESSION.md).

---

## 1. Architecture in one page

```
Vizzy editor (desktop-electron/vizzy)
  src/ai/*            AI panel, semantic snapshot, command API, streamed stage apply
        │
        ▼
Electron host (desktop-electron/electron)
  auth, SSE bridge, asset download, /ai-assets store, render probe, audio status
        │
        ▼
platform_api
  routers/ai_studio.py            authenticated API + SSE + assets + usage + history
  ai/studio/agents/*              prompt, design, image, reference
  ai/studio/planner.py            stage DAG + deterministic builders
  ai/studio/incremental.py        modify diff + scope
  ai/studio/validator.py          native/registry/audio/performance validation
  ai/studio/tasks.py              in-process task runner + cancellation
  ai/studio/orchestrator.py       real agent pipeline + stage streaming
  ai/studio/assets.py             provider bytes -> managed storage
  ai/studio/usage.py              cost estimation + budgets
```

The editor is the final authority. The backend never mutates a project directly;
it streams commands that the editor validates and applies in one undo group.

---

## 2. Configuration

### 2.1 Required

| Variable | Purpose |
|---|---|
| Provider API keys / key pool | Existing `platform_api` key configuration; AI Studio reuses it |
| `AI_STUDIO_ASSET_STORAGE_PATH` | Managed directory for generated images (default `./ai_studio_assets`) |
| `DATABASE_URL` | Same Postgres as the rest of `platform_api` |

### 2.2 Limits (all optional)

Every value has a safe default and is overridable:

| Variable | Default | Meaning |
|---|---|---|
| `AI_STUDIO_MAX_PLAN_STAGES` | 24 | plan stage budget |
| `AI_STUDIO_MAX_PLAN_COMMANDS` | 400 | commands per plan |
| `AI_STUDIO_MAX_STAGE_COMMANDS` | 200 | commands per stage |
| `AI_STUDIO_MAX_PLAN_ASSETS` | 12 | generated assets per plan |
| `AI_STUDIO_MAX_LAYERS` | 32 | design layers |
| `AI_STUDIO_MAX_PLAN_BYTES` | 1 MB | serialized plan size |
| `AI_STUDIO_MAX_ASSET_BYTES` | 20 MB | one generated image |
| `AI_STUDIO_MAX_ASSETS_TOTAL_BYTES` | 100 MB | all images in one build |
| `AI_STUDIO_MAX_ASSET_RETRIES` | 1 | provider retries |
| `AI_STUDIO_MAX_TEXT_CALLS` | 6 | LLM calls per task |
| `AI_STUDIO_MAX_TASK_COST_USD` | 0.75 | provider cost per task |
| `AI_STUDIO_MAX_SESSION_COST_USD` | 3.00 | reserved for session reuse |
| `AI_STUDIO_MAX_USER_COST_USD` | 25.00 | rolling per-account cap |
| `AI_STUDIO_MAX_CONCURRENT_TASKS` | 2 | active builds per user |
| `AI_STUDIO_MAX_CAPABILITIES_BYTES` | 512 KB | capability digest payload |
| `AI_STUDIO_MAX_COMPOSITION_BYTES` | 8 MB | semantic snapshot payload |
| `AI_STUDIO_TASK_TIMEOUT_SECONDS` | 300 | whole task timeout |
| `AI_STUDIO_MAX_TOTAL_NODES` | 80 | performance budget |
| `AI_STUDIO_MAX_HEAVY_NODES` | 8 | performance budget |
| `AI_STUDIO_MAX_HEAVY_EFFECTS` | 6 | performance budget |
| `AI_STUDIO_MAX_PARTICLES` | 4 | performance budget |
| `AI_STUDIO_MAX_RESOLUTION_PIXELS` | 8,294,400 | 4K budget |
| `AI_STUDIO_MAX_FRAME_MS` | 33 | measured preview budget |

Invalid values fall back to defaults; numeric minimums are clamped.

### 2.3 Model routing

AI Studio does **not** hardcode provider/model choices. It resolves three admin
operations through AI Routing:

| Operation | Used for | Fallback |
|---|---|---|
| `ai_studio_text` | brief, design, QA repair | configured text fallback chain |
| `ai_studio_vision` | reference analysis | vision-capable models in the chain, then OpenAI default |
| `visualizer_asset` | generated images | configured image fallback chain |

Operators change models in **Admin → Settings → AI Routing** or set per-model USD
costs in **Credits**, with no code deploy. Dashboard defaults below apply only
when no assignment exists.

### 2.4 Provider model defaults

- Text: `deepseek/deepseek-v4-flash`
- Vision: `openai/gpt-4o-mini` (`supports_vision` flag in the registry)
- Image: `fal/flux-pro` for studio assets

The vision adapter falls back to the registry's first vision model when the
requested provider has no multimodal support.

---

## 3. Cost controls

### 3.1 Pricing

The studio image operation is `visualizer_asset`.

- Migration `217` clones `background_image` pricing rows into
  `visualizer_asset` in `credit_pricing` and `ai_model_costs`.
- On a fresh install with no image pricing, run the admin pricing generator; the
  operation is already in `IMAGE_OPERATIONS`, so it appears automatically.
- Review any `needs_review` rows before approving.

Text cost is an **estimate** derived from the registry cost tier
(`~$0.0014/1K`). It is telemetry, not billing.

### 3.2 Per-call credit billing

AI Studio bills each provider call, so one build covers every model it uses:

| Operation | Charged when | Source pricing |
|---|---|---|
| `ai_studio_text` | brief, design, each QA repair | cloned from `channel_name` |
| `ai_studio_vision` | reference image analysis | cloned from `channel_description` |
| `visualizer_asset` | each generated image (not reused assets) | cloned from `background_image` |

A normal build uses two text calls plus one image per planned asset. Reference
recreation adds one vision call. Failed provider calls are refunded immediately;
failing or cancelling the task refunds every remaining charge.

`task.completed.credits` reports:

```json
{ "total": 400240, "displayTotal": 40.024, "calls": { "ai_studio_text": 2, "visualizer_asset": 1 } }
```

Insufficient balance fails the build with `402 INSUFFICIENT_CREDITS` before the
provider call. Admin pricing controls every operation; no credits are hardcoded.

### 3.3 Per-call telemetry

`ai_studio_usage` records one row per text or image call:

| Column | Meaning |
|---|---|
| `kind` | `text` / `image` |
| `provider`, `model` | resolved provider/model |
| `input_tokens`, `output_tokens` | provider usage or an estimate |
| `cost` | estimated USD |
| `latency_ms` | wall time |
| `metadata` | `estimatedTokens`, `planAssetId`, … |

Runs emit `usage.updated` and `task.completed.usage`. The panel shows the final
estimate.

### 3.4 Budgets

- Call cap per task.
- Task cost cap checked after every text/image call.
- Account cap checked before a task starts (`429 QUOTA_EXCEEDED`).
- Concurrency cap (`429 RATE_LIMITED`).

To raise a cap, set the environment variable and restart the API. No migration
is needed.

### 3.5 Cost report queries

```sql
-- 30-day spend by user
SELECT user_id, COUNT(*) AS calls,
       SUM(input_tokens) AS input_tokens,
       SUM(output_tokens) AS output_tokens,
       ROUND(SUM(cost)::numeric, 6) AS cost_usd
FROM ai_studio_usage
WHERE created_at > NOW() - INTERVAL '30 days'
GROUP BY user_id
ORDER BY cost_usd DESC;

-- most expensive builds
SELECT task_id, ROUND(SUM(cost)::numeric, 6) AS cost_usd,
       MAX(created_at) AS last_call
FROM ai_studio_usage
GROUP BY task_id
ORDER BY cost_usd DESC
LIMIT 25;

-- image vs text split
SELECT kind, COUNT(*) AS calls, ROUND(SUM(cost)::numeric, 6) AS cost_usd
FROM ai_studio_usage
GROUP BY kind;
```

---

## 4. Database and storage

### 4.1 Migrations

AI Studio owns:

| Revision | Contents |
|---|---|
| `214` | marketplace starter flag (pre-existing) |
| `215` | sessions, tasks, events, assets, changes, capability versions |
| `216` | usage telemetry |
| `217` | `visualizer_asset` pricing |
| `218` | asset dedupe key |
| `219` | per-call AI Studio text/vision pricing |
| `220` | provider-wide image pricing fallback |

Apply with the normal deployment migration step. Never edit an applied revision.

### 4.2 Asset storage

- Backend writes under `AI_STUDIO_ASSET_STORAGE_PATH/<session>/<asset>.<ext>`.
- Bytes are served by `GET /ai/studio/assets/{id}/content` with user ownership.
- The desktop host copies bytes to `userData/ai-assets/<session>/<asset>.<ext>`.
- Projects store only `/ai-assets/...`; never provider URLs or data URLs.
- Mount the asset directory on persistent storage and include it in backups.

### 4.3 Retention

There is no automatic cleanup yet. Suggested policy:

```sql
-- usage rows older than 180 days
DELETE FROM ai_studio_usage WHERE created_at < NOW() - INTERVAL '180 days';

-- events older than 90 days (keep task rows)
DELETE FROM ai_studio_events WHERE created_at < NOW() - INTERVAL '90 days';
```

Delete generated files for removed sessions from the asset root at the same time.

---

## 5. Operations

### 5.1 Task lifecycle

```
queued → running → succeeded
                 → failed
                 → cancelled
```

SSE: `GET /ai/studio/tasks/{task_id}/events`.

Useful events:

- `task.queued`, `task.started`, `task.completed`, `task.failed`, `task.cancelled`
- `plan.created`
- `stage.started`, `stage.commands`, `stage.completed`
- `asset.generating`, `asset.reused`, `asset.ready`, `asset.failed`
- `usage.updated`, `stream.failed`

Cancel:

```http
POST /ai/studio/tasks/{task_id}/cancel
```

The editor rolls the open undo group back on any terminal failure/cancel.

### 5.2 Health checks

- `GET /editor/capabilities` returns the last published registry.
- `GET /ai/studio/sessions/{id}` returns the task list.
- `GET /ai/studio/sessions/{id}/usage` returns calls, tokens, cost and recent rows.
- `GET /ai/studio/history/{composition_id}` returns applied changes.

### 5.3 History and revert

Every completed build writes an `ai_studio_changes` row with affected ids,
previous state and new state.

- `POST /ai/studio/history/{change_id}/revert` returns compensating commands for
  reversible (update-only) changes and marks the row reverted.
- Create-only changes return `409` with the explanation to use the editor's
  “Undo AI build”.

The editor-side revert button is still future work; the API contract is ready.

---

## 6. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `429 RATE_LIMITED` | concurrency cap | wait for the running build or raise `AI_STUDIO_MAX_CONCURRENT_TASKS` |
| `429 QUOTA_EXCEEDED` | account/task cost cap | inspect `ai_studio_usage`, raise cap deliberately |
| `task.failed` “timed out” | provider slow | check provider status, raise timeout if justified |
| `task.failed` “did not pass validation” | plan exceeded budgets/refs | inspect `details.issues`; adjust caps only deliberately |
| `AUDIO_NOT_LOADED` | no track in editor | load audio and retry; analysers were skipped |
| `AUDIO_IMPACT_DISABLED` | normaliser not computed | let the editor finish analysing the track |
| `SCOPE_SELECTION_MISSING` | prompt scoped but nothing selected | select a component or clear scope |
| `PLAN_ASSETS_PENDING` | images planned but not generated | check image provider keys and `asset.failed` |
| Asset 404 | storage file missing | verify the storage volume and backup restore |
| Reference analysis fails | vision key/model missing | verify OpenAI key and `supports_vision` model |
| Registry mismatch | stale editor build | rebuild the desktop editor and re-publish capabilities |

### Failure payload

`task.failed` carries `message` and, when available, `details` with:

- `issues` / `violations`
- `timeoutSeconds`
- `limit` / `cost` / `bytes`
- `field` (payload validation)

---

## 7. Security boundaries

- Provider keys exist only in `platform_api`; the host and editor never see them.
- The editor mutates only through the validated command API.
- Semantic snapshots never contain asset bytes or URLs.
- Asset imports use host-written `/ai-assets/...` URLs.
- Math formulas use a fixed identifier allowlist.
- Plans are bounded and validated before streaming.
- History/events are scoped by `user_id`.

See `05-AI-VISUALIZER-STUDIO.md` §15.1 for the control-to-test mapping.

---

## 8. Known limitations

- Beat/onset detection is not part of v1; audio reactivity uses frequency bands.
- Transparency is only requested from OpenAI image models; others are disclosed
  as opaque.
- Asset generation is sequential per build.
- Revert supports update-only changes; create-only changes use editor undo.
- Session-level cost caps are reserved until conversational sessions are reused.
- Asset/usage retention is manual.
- The in-process task manager is per API worker; a durable worker is a later slice.

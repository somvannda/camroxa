# AI Visualizer Studio — Initial Release Notes

**Status:** feature-complete for the initial desktop release (not deployed to
production `camxora.com` as of this branch).

**Desktop version:** 2.1.0
**Migration head:** `220`
**Vendored Rea/Vizzy hash:** recorded in `desktop-electron/vizzy/UPSTREAM.md`

---

## Highlights

### Native, editable AI compositions
- Natural language → validated native layers, nodes, spectrum, effects,
  analysers and automations.
- Live stage-by-stage application in the editor; one undo group per build.
- The renderer, layer engine, spectrum engine, audio engine and command format
  are reused, not duplicated.

### Conversational editing
- Semantic snapshot sent to the backend (no project file, no asset bytes).
- Incremental diff plans update only affected components.
- Selection-scoped prompts and revertable history for update-only changes.

### Generated imagery
- `visualizer_asset` image operation with pricing integration.
- Generated images stored on the backend, copied by the host into
  `userData/ai-assets`, imported into the Media panel through `asset.import`.
- Dedupe/reuse by prompt hash + size + model per user.
- Per-call credit billing for text, vision and image calls, with automatic
  refunds on failed or cancelled builds.
- Provider/model selection comes from the existing admin AI Routing assignments
  (`ai_studio_text`, `ai_studio_vision`, `visualizer_asset`), not hardcoded IDs.
- Transparency requested only from capable models, with honest disclosure.

### Audio intelligence
- `audio.status` dependency checks.
- Bass / mid / treble / overall analyzer presets.
- Bass-pulse and treble-shimmer audio-impact automations.
- Keyframe intro fade and optional math rotation.
- No beat detection in v1.

### Reference reconstruction
- Vision adapter with a 12 MB validated reference image.
- Structured reference analysis and optional template retrieval.
- Editable approximation with visible disclosure (no pixel-perfect claim).

### Reliability and operations
- JSON repair loops for agents, bounded plans, timeouts and cancellation.
- Usage/cost telemetry and per-task/account budgets.
- Plan validation for refs, native kinds, properties, automations, audio and
  performance.
- Prompt-injection and command-allowlist tests.
- Full regression runner: `python scripts/ai_studio_regression.py`.

---

## Migrations

| Revision | Purpose |
|---|---|
| `214` | marketplace starter flag (pre-existing) |
| `215` | sessions, tasks, events, assets, changes, capability versions |
| `216` | usage telemetry |
| `217` | `visualizer_asset` pricing seed |
| `218` | asset dedupe key |
| `219` | per-call AI Studio text/vision pricing |
| `220` | provider-wide image pricing fallback |

Apply all four before enabling the feature.

---

## Upgrade steps

1. Back up Postgres and the asset storage directory.
2. Run `alembic upgrade head` (220).
3. Configure provider keys/key pool and `AI_STUDIO_ASSET_STORAGE_PATH`.
4. Review `visualizer_asset` pricing rows in the admin console.
5. Deploy `platform_api`, then rebuild/publish the desktop editor.
6. Run the regression suite locally.
7. Smoke test: generate, modify, cancel, attach a reference, reopen the project.

No production deployment is performed by this branch.

---

## Compatibility

- Desktop editor command batches keep the `v: 1` contract.
- Projects store generated assets as stable `/ai-assets/...` URLs.
- Old projects without AI data open unchanged.
- Unknown AI event types are ignored by older editors.

---

## Known limitations

- No beat/onset detector; only frequency-band responsiveness.
- Transparency only for OpenAI image models; other providers are disclosed as
  opaque.
- Asset generation is sequential.
- Revert supports update-only changes; creates use editor undo.
- Session-level cost caps are reserved for reused conversational sessions.
- Retention for usage/events/assets is manual.
- In-process task runner is per worker until a durable queue slice.
- Reference recreation is explicitly approximate.

---

## Verification at release

- Backend AI Studio tests: **190**
- Desktop unit tests: **482**
- Desktop AI tests: **40**
- UI E2E: layout, stages, audio, reference, assets, save/reopen, disclosure
- All regression gates pass via `scripts/ai_studio_regression.py`

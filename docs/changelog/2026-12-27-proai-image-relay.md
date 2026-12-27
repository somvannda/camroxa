# Pro AI image relay: gpt-image-2.6 background + gpt-image-2.6-flare thumbnail

## Summary

Added the **Pro AI** (`proai`, https://pro-ai.cc) OpenAI-compatible image relay
as a new image provider so admins can route image operations between SLAI, FAL,
kie.ai, OpenAI and Pro AI in **Settings → AI Routing**.

Two models are registered, both requested at `quality="high"`:

| Model | Intended slot | Provider cost | Selling price |
|---|---|---|---|
| `gpt-image-2.6` | Background images | $0.015 / image | $0.02 / image |
| `gpt-image-2.6-flare` | Thumbnail images | $0.015 / image | $0.02 / image |

Both accept a reference image (`POST /v1/images/edits`), so the default
`background_text` thumbnail pipeline works with them.

## Product impact

- Admins can add a Pro AI key in **Key Pool → Pro AI** and pick the models in
  **Settings → AI Routing** for `background_image` / `thumbnail_image` (primary
  or image fallback chain), switching between SLAI and Pro AI without a deploy.
- Credit pricing is seeded in the database (no hardcoded price):
  - list price `credits_per_operation = 40,000` → 4 credits = **$0.02**
  - provider cost `external_cost_cents = 30,000` → 3 credits = **$0.015**
    at the $0.005 Global Credit Value (25% margin), for all image operations
  - `ai_model_costs` rows at `cost_usd = 0.015`
- Provider wallet balance (CNY) now appears on the admin dashboard via
  `GET /v1/usage`.

## Technical impact

- `platform_api/clients/proai_client.py` — new `ProaiClient`:
  - text-to-image via `POST /v1/images/generations`
  - reference edits via `POST /v1/images/edits` (multipart `image`)
  - always sends `quality="high"` and `response_format="b64_json"` (the relay's
    URL links expire quickly; inline base64 avoids that)
  - HTTP errors surface as `ExternalServiceError` with `details.status_code`
    (429/5xx retryable) so key-pool failover rotates keys
- `platform_api/config.py` — `PROAI_API_BASE_URL` (default `https://pro-ai.cc`)
- `platform_api/ai/registry.py`, `ai/types.py` — `proai` image provider and the
  two models (`supports_reference_image`, `supports_text_render`,
  `cost_tier="~$0.015/img"`); `DEFAULT_SUB_MODEL["proai"] = "gpt-image-2.6"`
- `platform_api/ai/providers/image/gateway.py`, `services/generation_service.py`,
  `services/image_dispatch.py`, `dependencies.py` — gateway dispatch + key pool
  wiring (`proai_client` / `proai_pool`)
- `platform_api/models/ai_routing_schemas.py` — `proai` accepted in routing
  assignments; `models/enums.py` — `AIService.PROAI`
- `platform_api/ai/capability_catalog.py` — catalog/audit includes `proai`
- `platform_api/routers/channel_setup.py` — channel logo/cover resize path now
  also covers `proai` results
- `platform_api/routers/health.py` — `/health` reports the `proai` pool
- `platform_api/services/provider_key_balance_service.py` — wallet balance via
  `GET /v1/usage` (CNY)
- `platform_api/services/batch_service.py`, `services/image_job_service.py` —
  thumbnail-capability error text mentions Pro AI
- Admin portal: `proai` added to Key Pool providers, AI Routing defaults,
  Credits model options, provider labels and the balance/health panels

## Files touched

- `platform_api/clients/proai_client.py` (new)
- `platform_api/config.py`
- `platform_api/ai/registry.py`, `platform_api/ai/types.py`,
  `platform_api/ai/capability_catalog.py`,
  `platform_api/ai/providers/image/gateway.py`
- `platform_api/dependencies.py`
- `platform_api/models/ai_routing_schemas.py`, `platform_api/models/enums.py`
- `platform_api/routers/channel_setup.py`, `platform_api/routers/health.py`
- `platform_api/services/generation_service.py`,
  `platform_api/services/image_dispatch.py`,
  `platform_api/services/provider_key_balance_service.py`,
  `platform_api/services/batch_service.py`,
  `platform_api/services/image_job_service.py`
- `platform_api/migrations/versions/226_proai_image_models_pricing.py` (new)
- `platform_api/tests/test_proai_client.py` (new) + registry, routing,
  capability, balance test updates
- `admin_portal/src/lib/provider-labels.ts`, `lib/usage-labels.ts`,
  `pages/key-pool/index.tsx`, `components/key-pool/health-summary.tsx`,
  `components/dashboard/provider-key-balances-panel.tsx`,
  `pages/credits/index.tsx`, `pages/settings/ai-routing-section.tsx`
- `platform_api/CHANGELOG.md`

## Migration/deploy

- New Alembic revision `226` (`down_revision = "225"`): seeds `credit_pricing`
  and `ai_model_costs` rows for `proai` × (`gpt-image-2.6`,
  `gpt-image-2.6-flare`) × all five image operations. Idempotent; downgrade
  removes the `proai` rows.
- Deploy order: merge to `main` → deploy (runs migration 226) → add the Pro AI
  key in **Key Pool → Pro AI** → set **Settings → AI Routing**:
  - `background_image` → `proai / gpt-image-2.6`
  - `thumbnail_image` → `proai / gpt-image-2.6-flare`
  - keep/share SLAI entries in the Image fallback priority list to switch back
    at any time.

## Tests

- `python -m pytest platform_api/tests/test_proai_client.py` (payload, edits
  multipart, b64/error mapping) plus updated registry/routing/capability/balance
  tests.
- `npm run build` and `npm test` in `admin_portal`.
- Live relay smoke test with `ProaiClient`: generations 1024×1024, edits
  1536×1024, and the real `background_text` pipeline (TH 042 prompt + generated
  BG 042 background) returned valid PNGs through `b64_json`.

## Follow-ups

- Rotate the Pro AI key shared in chat before adding it to production Key Pool.
- At `quality=high`, `/v1/images/generations` returns 1536×1152 (4:3) even when
  1536×1024 is requested; the app crop-fits backgrounds to 1920×1080. Edits
  return the requested 1536×1024.

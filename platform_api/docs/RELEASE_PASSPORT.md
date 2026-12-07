# Release Passport

AI provenance and destination eligibility for every generated track.

## Why this exists

On **2026-12-04** YouTube began excluding **Fully Gen AI** tracks from YouTube
Premium / YouTube Music subscription payouts. Fully AI tracks stay online and can
still earn ad revenue, but they no longer draw from the subscription pool. On
**2026-12-09** Tidal starts rejecting and removing wholly AI-generated
deliveries. Recommendation systems on YouTube, YouTube Music, Spotify and Deezer
also suppress low-quality AI output.

The distinction that decides the money is the disclosure tier:

| Tier | Meaning (YouTube examples) | Subscription payout |
|---|---|---|
| **No Gen AI** | Human audio; Auto-Tune or AI-assisted mastering only | Eligible |
| **Partly Gen AI** | Human vocals over AI backing; human audio with an AI video; AI-assisted lyrics then a human performance | Eligible |
| **Fully Gen AI** | Prompt → track, with every creative role AI-generated | **Excluded** (ads only) |

The same tier also changes distributor and store eligibility. Tidal now rejects
Fully Gen AI; TuneCore only distributes music from licensed-training models;
Spotify and Deezer tag and de-prioritise AI output.

## What the code does

`platform_api/services/release_passport.py` is a dependency-free policy engine.
It takes per-role evidence and returns:

- the disclosure tier (`none` / `partly` / `fully` / `unknown`) with confidence;
- per-platform **distribution**, **royalty** and **discovery** verdicts;
- structured warnings (`FULLY_AI_SUBSCRIPTION_EXCLUDED`, `TIDAL_REJECTION`,
  `DECLARED_TIER_MISMATCH`, `UNLICENSED_MODEL`, `AI_VOCALS`,
  `ORIGINALITY_RISK`, …);
- a pre-release checklist;
- a frozen JSON passport snapshot for the audit trail;
- automatic originality signals: the batch summary computes the closest title
  pair (ignoring “Official”, “Lyrics”, “Audio” suffixes) and the creator's
  uploads in the last 24 hours from `songs`, so `ORIGINALITY_RISK` fires without
  the client sending anything.

The evidence is the source of truth. The tier is never edited by hand; it is
recomputed on every read, so a policy change re-evaluates old tracks.

## Distributor declaration

`distributor_declaration(passport)` maps the verdict onto the answers a
distributor actually asks for:

| Field | Values |
|---|---|
| DDEX / YouTube `contains_ai` | `all`, `partly`, `none`, `unknown` |
| DistroKid audio | `all`, `part`, `none`, `unknown` |
| DistroKid lyrics / music | `true`, `false`, `null` (not attested) |
| Tidal delivery | `reject` for Fully Gen AI, otherwise `allow` |
| Artist is an AI persona | `null` — must be confirmed by the user |

The track GET, PUT and preview responses return it under `declaration`.

## API

All routes are under `/api/v3/provenance` and require a normal user session.
Every route verifies that the `songs` row belongs to the caller.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/policy` | Policy version, tiers and the Tidal effective date |
| `GET` | `/tracks` | Recent passports for the caller |
| `GET` | `/tracks/{song_id}` | Evidence + computed passport |
| `PUT` | `/tracks/{song_id}` | Upsert evidence, recompute and snapshot the passport |
| `POST` | `/tracks/{song_id}/preview` | Compute a passport from unsaved evidence |
| `GET` | `/tracks/{song_id}/passport` | Download the passport JSON |
| `GET` | `/batches/{batch_id}` | Aggregate verdict and warnings for the export screen |

### Example

```jsonc
// PUT /api/v3/provenance/tracks/<song_id>
{
  "title": "Night Drive",
  "artist": "Camxora",
  "contributions": {
    "lyrics": "human",
    "composition": "human",
    "vocals": "human",
    "instrumentation": "ai",
    "production": "ai_assisted",
    "artwork": "ai",
    "video": "ai"
  },
  "models": [
    { "provider": "Suno", "model": "chirp-hawk", "role": "instrumentation", "licensed": true }
  ],
  "originality": { "template_reuse": 0.2, "uploads_last_24h": 3 },
  "declared_tier": "partly"
}
```

Response (trimmed):

```jsonc
{
  "song_id": "…",
  "passport": {
    "schema": "camxora.release-passport/1",
    "tier": "partly",
    "tier_label": "Partly Gen AI",
    "confidence": "high",
    "platforms": [
      { "id": "youtube", "royalties": "eligible", "discovery": "neutral" },
      { "id": "tidal", "distribution": "allowed" }
    ],
    "warnings": [],
    "checklist": [ … ]
  }
}
```

## Integration points

1. **Export gate (shipped):** the YouTube merge/upload enqueue loads the batch
   summary and returns `ai_tier`, `ai_tier_label`, `subscription_payout_eligible`
   and `policy_warnings`. A Fully Gen AI upload is still allowed on YouTube, but
   the response states "ad revenue only" instead of staying silent. Tidal has no
   upload path yet, so `TIDAL_REJECTION` is a warning until one exists.
2. **UI (shipped):** selecting a history row in the desktop Music workspace
   opens the Release Passport card. It prefills the seven roles, offers one-click
   human-layer shortcuts (recorded vocals, wrote lyrics, played an instrument),
   previews the tier live through `POST /tracks/{id}/preview`, and saves the
   evidence with `PUT /tracks/{id}`.
3. **Distributor metadata:** map the passport tier onto DDEX
   `contains_ai` (`all` / `partly` / `none`) and the DistroKid AI credits.
4. **Channel health:** feed `ORIGINALITY_RISK` into the batch planner so a
   near-duplicate batch is warned before it is published, not after
   demonetization.

## Migration

`platform_api/migrations/versions/221_release_passport.py` creates
`track_provenance`, keyed by `(user_id, song_id)`, with JSONB evidence,
denormalised tier and a frozen passport snapshot.

## Tests

```bash
python -m pytest platform_api/tests/test_release_passport.py -q
```

The suite covers each YouTube example, the Tidal date boundary, declared-tier
mismatch, unlicensed models, AI vocals and originality risk.

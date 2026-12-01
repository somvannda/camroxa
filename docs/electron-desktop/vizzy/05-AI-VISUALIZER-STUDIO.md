# AI Visualizer Studio — Requirements, Architecture & Action Plan

> **Document ID:** CAMXORA-ED-VZ-AIS-01
> **Version:** 1.0.0
> **Status:** Direction approved; Phase 1 ready
> **Target editor:** Vizzy (`desktop-electron/vizzy`), hosted in the Electron `WebContentsView`
> **Backend:** `platform_api/` (existing AI gateways, auth, credits, storage)
> **Last updated:** 2026-11-30

---

## 1. Purpose

Add an AI creation and editing layer to the existing Vizzy visual editor.

The AI must:

- turn a natural-language prompt into a complete, native, editable visualizer;
- generate and import required image assets;
- configure native layers, effects, spectrums, analysers and automations;
- apply changes live so the user can watch the template build in the preview;
- support iterative conversational editing of the current composition;
- validate before committing and never leave a partial composition;
- reuse the existing renderer, layer engine, spectrum engine, audio engine and export pipeline.

The editor remains the single source of truth. The AI never gets its own composition format, renderer or layer engine.

---

## 2. Confirmed decisions

| Decision | Value |
|---|---|
| “Existing visual editor” | Vizzy in `desktop-electron/vizzy` — **confirmed** |
| Working branch / worktree | `feature/ai-visualizer-studio` at `G:\Developments\Projects\camxora-ai-studio` |
| Editor source location | **Inside the repo** at `desktop-electron/vizzy`; no AI implementation in `G:/Developments/Rea/editor` |
| AI UI location | **Inside the editor**, in the left column below the composition panel |
| Timeline layout | Timeline moves right and spans the **preview + inspector** width; only the left column is reserved, full-height, for composition + AI |
| Live preview | Required. Commands apply to the live project as stages complete |
| Iterative editing | Required. Chat continues on the current composition and preserves unrelated components |
| Undo | Whole AI build is one undo group; individual AI changes are revertible as compensating changes |
| Backend deployment | Modular monolith in `platform_api/ai/studio`; split into services later only if volume justifies it |

---

## 3. Scope and non-goals

### 3.1 In scope

1. Prompt → native composition.
2. Automatic image generation and import.
3. Spectrum, analyser, automation and effect configuration.
4. Real-time build progress in the editor.
5. Conversational edits to the current composition.
6. Reference-image reconstruction (later phase).
7. Validation, rollback, cancellation, history and undo.
8. Reuse of existing providers, auth, credits and storage.

### 3.2 Out of scope for v1

1. Replacing or rewriting the renderer.
2. A second composition format.
3. Inventing unsupported effects, spectrum types or automation types.
4. Per-item effects (the renderer applies global and per-layer effects only).
5. Conditional automation and beat/onset detection (not implemented in the editor).
6. Flattening the result into a single image or video.
7. Unrestricted agent access to the editor or filesystem.
8. Overwriting an existing user project without confirmation.
9. Regenerating the whole composition for a small edit.
10. Depending on one AI provider.

---

## 4. Verified editor constraints (do not invent)

These are facts from the current source. Every agent and prompt must respect them.

| Area | Verified constraint |
|---|---|
| Node kinds | 31 `NodeKind` values, 26 scene classes |
| Spectrum | Types are **Circle, Bars, Custom, Image**; `mirror` is a toggle; draw modes are **Curve, Line, Plexus, Point**; fill is **Fill/Stroke** |
| Spectrum presets | 32 presets: Circle 12, Bars 6, Custom 14 |
| Effects | 66 implemented definitions across 10 categories |
| Effect targets | `global` or composition layer id; item targets are recorded but **not rendered** |
| Analysers | One `Analyzer` model; providers `goertzel` / `filter bank`; frequency range is the only way to make bass/mid/treble |
| Analyser default | `frequencyRange` default is **20–130 Hz** (narrow bass); full-range must be set explicitly |
| Automation types | `property` (keyframes), `audioImpact`, `math` only |
| Easing | 31 named curves + legacy `hold`, `ease-in`, `ease-out` |
| Conditional automation | `Comparator`/`threshold` fields exist but there is no evaluator |
| Beat detection | Not implemented; only a BPM grid and markers |
| Audio impact | Needs a loaded audio buffer and `audioImpactMax > 0`; otherwise output stays at minimum |
| Project snapshot | `format: "studio-project"`, `version: 1`, max 64 MB |
| Snapshot restore | `applyProjectSnapshot()` calls `history.clear()`; full restore is **not** an undoable edit |
| Asset URLs | Uploads are data URLs; `camxora-media://local/<token>` tokens are process-lifetime only |
| Timeline | `start`/`duration` are absolute seconds; `trackRow` is the lane; composition layers define draw order |
| Renderer | WebGL2 / three.js; global and per-layer effect chains; native export and offscreen render window exist |

---

## 5. Source ownership and sync contract

### 5.1 Current problem

`desktop-electron/vizzy/src` is copied from `G:/Developments/Rea/editor` by `desktop-electron/scripts/sync-vizzy.mjs`. The script wipes `src` and `public` before copying. Any AI code placed in `src` today is deleted on the next sync.

### 5.2 Required change

Make the AI code Camxora-owned **inside** `desktop-electron/vizzy`.

| Path | Owner | Sync behavior |
|---|---|---|
| `desktop-electron/vizzy/src/ai/**` | Camxora | **Preserved**; never deleted or overwritten |
| `desktop-electron/vizzy/src/ai/ai.css` | Camxora | Linked from `index.html` after the base stylesheet; excluded from the upstream hash |
| `desktop-electron/vizzy/src/host/**` | Camxora | Already copied from `patches/` |
| `desktop-electron/vizzy/src/main.ts` | Upstream + anchored patch | AI hook added by `replaceOnce` |
| `desktop-electron/vizzy/src/**` (other) | Upstream Rea | Copied as today |
| `desktop-electron/vizzy/public/**` | Upstream Rea | Pruned/copied as today |

Implementation requirements:

- **AIS-SYNC-01** Add a `PRESERVED_SRC` list in `sync-vizzy.mjs` containing `ai`.
- **AIS-SYNC-02** When wiping `src`, skip `src/ai`; when copying from Rea, skip `src/ai` (so an upstream folder cannot overwrite Camxora AI code).
- **AIS-SYNC-03** Link `src/ai/ai.css` from `index.html` after the base stylesheet.
- **AIS-SYNC-04** Add an anchored `main.ts` patch that installs the AI editor bridge.
- **AIS-SYNC-05** Update `scripts/check-vizzy-parity.mjs` to ignore `src/ai/**` and the AI hook block.
- **AIS-SYNC-06** Update `vizzy/UPSTREAM.md` with the new owned-path table.
- **AIS-SYNC-07** If upstream later adds `src/ai`, move Camxora code to `src/camxora/ai` before syncing; never merge blindly.

**Deliverable:** `npm run vizzy:sync` preserves AI code, `npm run vizzy:parity` passes, and the editor still builds.

---

## 6. Editor UI / UX requirements

### 6.1 Target layout

The AI panel lives **inside the editor** so the user can watch the live preview while the AI builds.

```
┌ topbar ──────────────────────────────────────────────────────────────┐
│ rail tabs (Composition / Analyzers / Effects / Automations / ...)     │
├──────────────────────┬───────────────────────────┬────────────────────┤
│ composition / panel  │ preview                   │ inspector          │
│                      │                           │ (Objects)          │
│ ── splitter ──       │                           │                    │
│ AI Studio chat       │                           │                    │
│ transcript           │                           │                    │
│ progress             │                           │                    │
│ prompt composer      │                           │                    │
│                      ├───────────────────────────┴────────────────────┤
│                      │ timeline (preview + inspector width)            │
└──────────────────────┴─────────────────────────────────────────────────┘
```

- Left column: rail tabs, current panel, AI Studio panel below — **full height**, topbar to status bar.
- Center+right top: preview on the left, inspector on the right.
- Bottom: timeline spans the **combined preview + inspector width**, starting at the preview’s left edge and ending at the inspector’s right edge.
- Only the left column is reserved for the full-height composition + AI workspace.
- Status bar: full width.
- The AI panel and composition panel are separated by a vertical-resize splitter.
- The inspector ends where the timeline begins; the timeline is not broken by the inspector column.

### 6.2 AI panel anatomy

1. **Header** — “AI Studio”, status dot, model badge, new chat, history, collapse.
2. **Transcript** — user/assistant messages, plan summaries, stage cards, warnings.
3. **Progress** — discrete stages from real events: understanding, capabilities, designing, generating assets, creating layers, configuring spectrum, configuring analysers, connecting automations, applying effects, validating.
4. **Composer** — prompt textarea, attach reference image, style/aspect/resolution quick controls, scope chip, Generate/Modify, Stop.
5. **Result actions** — Undo AI build, Save as template, Export, Continue chatting.

### 6.3 Interaction rules

- **Live build:** apply each stage to the live project as it arrives; preview updates without a modal.
- **Atomic undo:** all stages belong to one `History` group; one undo removes the whole AI build.
- **Failure:** any stage failure rolls back the uncommitted group and shows the failing stage.
- **Cancel:** stops future stages, rolls back the uncommitted group, leaves the previous composition intact.
- **Iterative edit:** after a build, prompts modify the current composition; only affected components change.
- **Scope:** if an object/layer is selected, show a scope chip (e.g. “Scope: Spectrum”) and let the user toggle “selection only”.
- **New vs modify:** empty project → generate; non-empty project → default “Modify”, with a separate “New project from prompt” action that warns about replacement.
- **Reference image:** attach to composer; used for recreation, not as a composition asset unless requested.
- **History:** AI changes appear as labelled undo entries; “Revert this AI change” creates a compensating change.
- **Accessibility:** keyboard-first, `aria-live` progress, focus management, reduced-motion support.
- **Persistence:** panel size, collapsed state and last session id persist outside the project JSON.

### 6.4 Layout requirements

- **AIS-UI-01** Add `#ai-panel` and `#ai-split` to the editor DOM.
- **AIS-UI-02** CSS grid for layout 1: left column spans the full content height; timeline spans the combined preview + inspector width and sits below both.
- **AIS-UI-03** Keep `--compositor`, `--inspector`, `--timeline` variables; add `--ai-panel-h`.
- **AIS-UI-04** Persist panel sizes in `localStorage` under `studio:aiLayout`.
- **AIS-UI-05** Layout presets 2/3/4 keep their current behavior; AI panel collapses to a drawer or hides.
- **AIS-UI-06** Minimum widths: left 280 px, preview 420 px, inspector 220 px; timeline min height 120 px.
- **AIS-UI-07** No overlap at 1280×720, 1440×900, 1920×1080.
- **AIS-UI-08** Editor remains usable while the AI panel is generating.
- **AIS-UI-09** Timeline is continuous under preview + inspector; no inspector column break.
- **AIS-UI-10** Left column splitter resizes composition vs AI chat; width splitter resizes left column vs preview.

Target grid shape:

```css
grid-template-columns:
  var(--compositor) 6px minmax(0, 1fr) 6px var(--inspector);
grid-template-rows:
  var(--topbar) auto var(--comp-h) 5px minmax(0, 1fr)
  var(--track-size) 22px;
grid-template-areas:
  "top      top      top      top      top"
  "rail     splitL   stage    splitR   inspector"
  "compos   splitL   stage    splitR   inspector"
  "aisplit  splitL   stage    splitR   inspector"
  "ai       splitL   stage    splitR   inspector"
  "ai       splitL   timeline timeline timeline"
  "status   status   status   status   status";
```

**Deliverable:** a working AI panel shell with chat, progress and composer inside the editor; timeline spans preview + inspector; sizes persist.

---

## 7. Editor Capability Registry

### 7.1 Principle

The registry is generated from the editor at runtime. Do not hand-maintain capability lists inside AI prompts.

### 7.2 Generation sources

| Section | Source |
|---|---|
| Canvas | `Project` fields + resolution/aspect controls |
| Layers | `CompositionLayer` + `LayerNode` controllers |
| Node types | `createNode(kind)` + `createControllerSetups()` |
| Spectrums | `SpectrumNode` + `spectrum-catalogue.json` |
| Effects | `EFFECT_CATALOGUE` / `IMPLEMENTED_EFFECTS` |
| Analysers | `createAnalyzer()` + `analyzerControllerSetups()` |
| Automations | `Automation`, `AudioImpactSettings`, `EASING_OPTIONS` |
| Animations | keyframe/math/audioImpact + built-in node animation params |
| Shaders | `ShaderItemNode` + globals + layer textures |
| Assets | `MediaAsset` + supported MIME types |
| Compatibility | effect target scopes, analyser binding, 2D/3D layer rules, automation targets |
| Performance | static classification derived from node/effect categories |

### 7.3 Registry contract

```ts
interface EditorCapabilityRegistry {
  schemaVersion: 1;
  registryVersion: string;       // editor build id + registry schema
  editorVersion: string;
  generatedAt: string;
  canvas: CanvasCapabilities;
  layers: LayerCapabilities[];
  nodeTypes: NodeTypeCapabilities[];
  spectrums: SpectrumCapabilities[];
  effects: EffectCapabilities[];
  analysers: AnalyserCapabilities[];
  automations: AutomationCapabilities[];
  animations: AnimationCapabilities[];
  shaders: ShaderCapabilities[];
  assets: AssetCapabilities[];
  performance: PerformanceClass[];
}
```

Each capability must expose: `id`, `name`, `description`, `category`, `parameters[]`, `defaults`, `min/max`, `options`, `dependencies`, `compatibility`, `targetScope`, `performance`, `version`.

### 7.4 Registry actions

- **AIS-REG-01** Define `registry-types.ts`.
- **AIS-REG-02** Implement `buildCapabilityRegistry()` with a probe `NodeContext`.
- **AIS-REG-03** Enumerate all node kinds and analyzer controllers; fail loudly on unknown kinds.
- **AIS-REG-04** Include spectrum presets and effect target scopes.
- **AIS-REG-05** Add `registryVersion` derived from the editor build + schema.
- **AIS-REG-06** Add `capabilities.get` bridge command.
- **AIS-REG-07** Add unit tests: every kind produces a registry entry; effect count and spectrum types match the source.
- **AIS-REG-08** Add a compact “capability digest” generator for LLM prompts (IDs, names, key params), while the full registry remains the validation source.

**Deliverable:** `capabilities.get` returns a complete, versioned registry that the backend can validate against.

---

## 8. Editor Command API and transactions

### 8.1 Principle

All AI mutations go through validated editor commands. No agent mutates renderer internals, three.js objects or arbitrary fields.

### 8.2 Command set (v1)

| Group | Commands |
|---|---|
| Project | `project.update` |
| Layers | `layer.create`, `layer.update`, `layer.delete`, `layer.reorder`, `layer.moveNode` |
| Nodes | `node.create`, `node.update`, `node.delete`, `node.duplicate`, `node.setProps`, `node.reorder` |
| Assets | `asset.import`, `asset.remove` |
| Analysers | `analyzer.create`, `analyzer.update`, `analyzer.delete`, `analyzer.bind` |
| Effects | `effect.create`, `effect.update`, `effect.delete`, `effect.reorder` |
| Automations | `automation.create`, `automation.update`, `automation.delete` |
| Read/validate | `snapshot.get`, `validate`, `audio.status` |
| Internal transaction | `group.begin`, `group.commit`, `group.rollback` |

Every command must:

1. validate arguments against the registry;
2. resolve referenced IDs;
3. check dependencies and target scope;
4. mutate only through existing editor helpers;
5. record inverse data for undo;
6. return `{ ok, data, affectedIds, warnings }`.

### 8.3 Batch and transaction contract

```ts
interface CommandBatch {
  v: 1;
  groupId: string;
  transactionId: string;
  label: string;
  stage: string;
  registryVersion: string;
  expectedRevision: number;
  commands: EditorCommand[];
}

interface CommandResult {
  ok: boolean;
  transactionId: string;
  applied: string[];       // client command ids
  idMap: Record<string, string>;
  affectedIds: string[];
  warnings: ValidationIssue[];
  validation?: ValidationReport;
}
```

- Commands may reference newly created objects through `clientId`.
- The editor returns `idMap` so later stages can target them.
- A group is one `History` entry; stage results are visible immediately but rollback together.
- `expectedRevision` rejects stale plans when the user edited manually during generation.

### 8.4 Command actions

- **AIS-CMD-01** Define `command-types.ts`.
- **AIS-CMD-02** Add `History.group()` / transaction support in `undo.ts`.
- **AIS-CMD-03** Implement project/layer/node commands.
- **AIS-CMD-04** Implement effect/analyzer/automation commands.
- **AIS-CMD-05** Implement asset import with stable URLs.
- **AIS-CMD-06** Implement preflight + post-validation.
- **AIS-CMD-07** Implement rollback on any command/validation failure.
- **AIS-CMD-08** Implement `idMap` and stale-revision checks.
- **AIS-CMD-09** Unit tests for every command and rollback.
- **AIS-CMD-10** E2E: create/configure/undo a complete composition via commands.

**Deliverable:** a transactional command API with one undo entry per AI build and no partial state on failure.

---

## 9. Composition plan and stage protocol

### 9.1 Plan shape

```ts
interface CompositionPlan {
  planId: string;
  sessionId: string;
  version: 1;
  registryVersion: string;
  intent: "create" | "modify" | "recreate";
  summary: string;
  assumptions: string[];
  assets: AssetTask[];
  stages: PlanStage[];
  validation: ValidationExpectations;
}

interface PlanStage {
  id: string;
  title: string;
  dependsOn: string[];
  commands: EditorCommand[];
}
```

### 9.2 Stage order for live build

1. `assets` — generate/download/import required assets.
2. `project` — canvas, resolution, duration, background.
3. `background` — background image layer.
4. `hero` — artwork/foreground objects.
5. `spectrum` — spectrum nodes and layers.
6. `analysers` — analyzers and bindings.
7. `automations` — audio impact, keyframes, math.
8. `effects` — global/layer effects.
9. `validate` — final validation.
10. `open` — select the result and focus the preview.

Independent stages may execute concurrently; dependent stages must wait. The editor applies stages in order, so the preview grows visibly.

### 9.3 Plan actions

- **AIS-PLAN-01** Define JSON schema + Pydantic models.
- **AIS-PLAN-02** Define stage IDs and dependency rules.
- **AIS-PLAN-03** Add plan size limits (max stages, commands, assets).
- **AIS-PLAN-04** Add plan validation against the registry.
- **AIS-PLAN-05** Add stage result reporting.
- **AIS-PLAN-06** Add stale-plan and revision handling.

**Deliverable:** a versioned plan contract that both backend and editor validate.

---

## 10. Backend orchestrator

### 10.1 Location

`platform_api/ai/studio/` as a modular package inside the existing FastAPI app. Do not create a separate service yet.

### 10.2 Modules

```
platform_api/ai/studio/
  models.py          # Pydantic plan/session/task/event schemas
  capabilities.py    # registry loading/versioning/digest
  orchestrator.py    # session + stage coordination
  agents/
    prompt_understanding.py
    composition_design.py
    layer_management.py
    spectrum.py
    analyser.py
    automation.py
    effects.py
    animation.py
    image_generation.py
    qa.py
  planner.py         # dependency graph + conflict resolution
  builder.py         # plan -> command batches
  validator.py       # schema/dependency/visual/performance checks
  tasks.py           # task manager, cancellation, event stream
  assets.py          # generated asset storage/metadata
  history.py         # AI change history/revert
  router.py
```

### 10.3 Agent execution policy

- Do not make 10 separate LLM calls per prompt by default.
- Use LLM calls for: brief/design, plan generation, QA repair.
- Implement spectrum/layer/analyser/automation/effect/image work as deterministic modules and tool-like functions.
- Every LLM output is untrusted and validated.
- Model selection is configurable per task: reasoning model for planning/QA, cheaper model for briefs, configured image model for assets.
- Reuse `TextProviderGateway` with JSON mode/fallback and `ImageProviderGateway` with provider fallback.
- Enforce timeouts, retries, max tokens, max assets and cost caps.

### 10.4 Orchestrator actions

- **AIS-ORCH-01** Define session/task/event models.
- **AIS-ORCH-02** Implement task manager with cancellation.
- **AIS-ORCH-03** Implement stage scheduler with dependencies and concurrency limits.
- **AIS-ORCH-04** Implement prompt understanding + design call.
- **AIS-ORCH-05** Implement plan generation + schema repair.
- **AIS-ORCH-06** Implement deterministic builders for each domain.
- **AIS-ORCH-07** Implement conflict resolution and QA retry loop.
- **AIS-ORCH-08** Implement real event emission (no fabricated percentages).
- **AIS-ORCH-09** Implement cost/usage tracking per session.
- **AIS-ORCH-10** Integration tests with a fake text/image provider.

**Deliverable:** a backend that turns a prompt + composition context + registry into a validated plan and streams real stage events.

---

## 11. Image generation and asset pipeline

### 11.1 Reuse

Reuse:

- `platform_api/ai/providers/image/gateway.py`
- `platform_api/ai/registry.py` image model registry
- `platform_api/services/image_dispatch.py`
- existing key pools, credits, pricing, rate limits
- desktop `paths.images` / `userData` storage

### 11.2 Required additions

- Add a studio image operation (e.g. `visualizer_asset`) to `Operation`, `OPERATION_SERVICE_TYPE`, routing and pricing.
- Add first-class asset metadata: prompt, negative prompt, provider, model, width, height, aspect, transparent, seed, cost, status, retries, composition/session.
- Add a direct “generate one studio asset” path; do not force batch/song image-job semantics.
- Add transparency capability metadata per provider/model; only request transparency where supported.
- Add asset dedupe/reuse by prompt hash + size + model within a user.
- Add max asset count, max bytes, timeout and cost cap per session.

### 11.3 Asset flow

```
Plan asset task
  → backend generates via ImageProviderGateway
  → backend stores bytes + metadata (ai_studio_assets)
  → host downloads bytes to userData/ai-assets/<session>/<id>.<ext>
  → editor asset.import registers MediaAsset with stable /ai-assets/... URL
  → node.create references the asset id
  → preview renders it
```

**Stable URL rule:** do not persist `camxora-media://local/<token>` in a project. Add `/ai-assets/*` serving from userData through the vizzy protocol, or a persisted media token scheme.

### 11.4 Asset actions

- **AIS-ASSET-01** Add studio operation + pricing migration.
- **AIS-ASSET-02** Add studio asset table/model.
- **AIS-ASSET-03** Implement generate → store → metadata.
- **AIS-ASSET-04** Implement host download to `ai-assets`.
- **AIS-ASSET-05** Implement `/ai-assets/*` serving.
- **AIS-ASSET-06** Implement `asset.import` in the editor.
- **AIS-ASSET-07** Implement dedupe/reuse and cost logging.
- **AIS-ASSET-08** Implement transparency capability handling.
- **AIS-ASSET-09** E2E: generate an image, import, reopen project, still renders.

**Deliverable:** generated images are independent files, served by stable URLs, visible in the Media panel and editable like any uploaded asset.

---

## 12. Audio intelligence

### 12.1 Constraints

- Audio impact requires a loaded audio buffer and `audioImpactMax > 0`.
- The editor has no beat/onset detector.
- Bass/mid/treble are created by configuring analyzer frequency ranges and binding them.

### 12.2 Mapping

| Intent | Native implementation |
|---|---|
| Bass reaction | analyser range 20–250 Hz |
| Mid reaction | analyser range 250–2000 Hz |
| Treble reaction | analyser range 2000–8000 Hz |
| Overall energy | analyser range 20–16000 Hz |
| Beat-driven motion | keyframes on the BPM grid; **not** audio detection |
| Intro/outro | keyframes with easing |
| Continuous motion | math automation |

### 12.3 Audio actions

- **AIS-AUD-01** Add `audio.status` command (loaded, name, duration, impactMax).
- **AIS-AUD-02** Add analyzer presets for bass/mid/treble/overall.
- **AIS-AUD-03** Add audio-impact automation builder.
- **AIS-AUD-04** Add keyframe/math automation builder.
- **AIS-AUD-05** Validate audio dependency; warn/fail when audio is absent or impactMax is 0.
- **AIS-AUD-06** E2E: load a track, build an audio-reactive composition, verify motion.
- **AIS-AUD-07** Document that beat detection is not part of v1.

**Deliverable:** AI-generated compositions react to the loaded track, with honest limits.

---

## 13. Conversational editing and history

### 13.1 Context

Send a **semantic snapshot**, not the whole project file:

- project header and canvas;
- layer tree and node summaries (IDs, kinds, names, key properties);
- effect targets and params;
- analyzer bindings;
- automation targets and settings;
- assets metadata (no binary data);
- selection and audio status;
- registry version.

Never send asset bytes or full base64 URLs to the LLM.

### 13.2 Editing rules

- Identify the minimum affected components.
- Emit only commands for those components.
- Preserve all unrelated IDs, positions, bindings and effects.
- Validate that the affected set matches the plan’s declared scope.
- Never rebuild the whole composition for a minor change.

### 13.3 History

Store: instruction, interpretation, affected IDs, previous values, new values, status, timestamp, session/task id.

- “Undo AI build” uses the editor’s history group.
- “Revert this change” creates a compensating transaction for the recorded components, so later work is preserved.
- History is per user + composition; never cross-user.

### 13.4 Conversation actions

- **AIS-CONV-01** Implement semantic snapshot serializer.
- **AIS-CONV-02** Implement incremental plan generation.
- **AIS-CONV-03** Implement change history table + API.
- **AIS-CONV-04** Implement revert-as-compensating-change.
- **AIS-CONV-05** Implement selection-scoped prompts.
- **AIS-CONV-06** E2E: “make the spectrum bigger”, “change colors”, “move artwork up”, “add waveform”, “react to bass” preserve unrelated state.

**Deliverable:** iterative chat edits the current template safely and undoably.

---

## 14. Validation and QA

### 14.1 Stages

1. **Schema** — valid plan/command shape, IDs, types, enums, ranges.
2. **Dependency** — assets, nodes, layers, analyzers, effect targets, automation targets exist.
3. **Visual** — canvas bounds, obvious overlap, text visibility, layer ordering.
4. **Rendering** — no missing assets, no shader compile errors, no unsupported effects.
5. **Performance** — heavy node/effect counts, resolution, layer count, measured frame time where possible.

### 14.2 Rules

- Editor-side preflight is mandatory; backend validation is not sufficient.
- A failed stage rolls back the open group.
- A composition that cannot render reliably must not pass final validation.
- Warnings are shown in the AI panel and editor warnings chip.
- QA may retry with fixes within a configured limit; never claim success before the editor confirms the commit.

### 14.3 Validation actions

- **AIS-QA-01** Implement schema/dependency validator.
- **AIS-QA-02** Implement visual bounds/overlap checks.
- **AIS-QA-03** Implement effect target and automation target checks.
- **AIS-QA-04** Implement performance classification and budget warnings.
- **AIS-QA-05** Implement optional render probe (frame capture + shader errors + frame time).
- **AIS-QA-06** Implement QA retry loop with a hard limit.
- **AIS-QA-07** Unit tests for each failure class.

**Deliverable:** no invalid composition is committed silently.

---

## 15. Security and reliability

- **AIS-SEC-01** Command allowlist; no arbitrary field writes, no `eval`, no shell.
- **AIS-SEC-02** All generated values validated against the registry.
- **AIS-SEC-03** API keys only in the backend; the editor never sees provider secrets.
- **AIS-SEC-04** Host-mediated AI requests with the existing auth session.
- **AIS-SEC-05** Per-user session ownership and quotas.
- **AIS-SEC-06** Asset paths only from host-managed storage; never from LLM text.
- **AIS-SEC-07** Treat prompts, lyrics, project names, uploaded images and model output as untrusted; never let them override system instructions or permission.
- **AIS-SEC-08** Limit shader source size and validate compilation; no network access from shaders.
- **AIS-SEC-09** Plan/command/asset size limits and timeouts.
- **AIS-SEC-10** Audit log for AI commands and cancellations.

### 15.1 Implemented controls

| Control | Implementation | Tests |
|---|---|---|
| SEC-01 command allowlist | `validator.KNOWN_COMMANDS`; no `eval`/shell/process ops; editor executor only dispatches known `op` values | `test_ai_studio_security.py` |
| SEC-01 field writes | Plans only emit native commands from deterministic builders; unknown properties and paths fail capability checks | `test_ai_studio_validation.py` |
| SEC-02 registry validation | Node kinds, spectrum types, effects, paths and properties are validated against the editor digest | validator + scenario tests |
| SEC-03 keys | Provider keys stay in backend key pools; the editor/host never receive them | host/client tests |
| SEC-04 auth | Host performs all AI HTTP with the user's access token; the view has only sanitized IPC | host tests |
| SEC-05 ownership/quotas | Every repository read is scoped by `user_id`; account/task/concurrency budgets | router/usage tests |
| SEC-06 assets | Bytes come from providers, stored under a managed root; the editor imports host-written `/ai-assets/...` URLs only | asset storage + protocol tests |
| SEC-07 injection | System prompts mark prompts, context, layer names and image text as untrusted data; injection text stays in user JSON | `test_ai_studio_security.py` |
| SEC-07 formula | Math formulas use a fixed identifier allowlist and reject shell/JS identifiers | security + validation tests |
| SEC-08 shaders | The design agent may not emit shader source; only the node kind is accepted, and shader compilation stays editor-authoritative | security test + design prompt |
| SEC-09 limits | Plan/payload/asset/command/cost/timeout budgets with env overrides | limits/usage/asset tests |
| SEC-10 audit | `ai_studio_events` stream and `ai_studio_changes` history (instruction, affected ids, previous/new state) | router/orchestrator tests |

**Residual notes:** no new OS sandbox was added — Electron context isolation and the
preload allowlist remain the outer boundary; provider prompts are treated as data,
but model quality is not a security guarantee, so the planner/validator stay mandatory.

**Deliverable:** least-privilege AI integration with a clear security review.

---

## 16. Data model and persistence

New tables (Postgres, Alembic migrations, UUID keys, JSONB, timestamps):

| Table | Purpose |
|---|---|
| `ai_studio_sessions` | user, composition key, status, title, created/updated |
| `ai_studio_tasks` | session, type, status, prompt, options, error, timings |
| `ai_studio_events` | task, sequence, type, payload, created |
| `ai_studio_assets` | session, prompt, provider, model, size, storage key, cost, status |
| `ai_studio_changes` | session, task, instruction, interpretation, affected IDs, previous/new state, status |
| `ai_studio_usage` | provider, model, input/output tokens, estimated cost, latency per call |
| `editor_capability_versions` | registry version, editor version, JSONB registry, created |

Composition identity: use `user_id + project_id` and the host project path/key; do not assume `project.id` is globally unique.

**AIS-DATA-01** Add migrations and models.
**AIS-DATA-02** Add repositories following existing conventions.
**AIS-DATA-03** Add retention/cleanup policy for assets/events.
**AIS-DATA-04** Add indexes for session/task lookup.

**Deliverable:** durable sessions, tasks, events, assets and change history.

---

## 17. API endpoints

All endpoints use the existing authentication/authorization infrastructure.

| Method | Path | Purpose |
|---|---|---|
| POST | `/ai/studio/generate` | New composition from prompt |
| POST | `/ai/studio/modify` | Edit current composition |
| POST | `/ai/studio/recreate` | Reconstruct from reference image |
| GET | `/ai/studio/tasks/{id}` | Task status |
| GET | `/ai/studio/tasks/{id}/events` | SSE stage/event stream |
| POST | `/ai/studio/tasks/{id}/cancel` | Cancel |
| GET | `/ai/studio/sessions/{id}` | Session + messages |
| GET | `/ai/studio/history/{compositionId}` | AI change history |
| POST | `/ai/studio/history/{id}/revert` | Revert a change |
| GET | `/ai/studio/assets/{id}` | Asset metadata |
| GET | `/ai/studio/assets/{id}/content` | Asset bytes |
| GET | `/editor/capabilities` | Latest registry (or host-cached) |

**AIS-API-01** Implement request/response models.
**AIS-API-02** Implement SSE with real events and heartbeats.
**AIS-API-03** Implement cancellation and idempotency.
**AIS-API-04** Implement error envelopes consistent with `platform_api`.
**AIS-API-05** Add OpenAPI and desktop API type regeneration.

**Deliverable:** a documented, authenticated API the desktop host can call.

---

## 18. Testing

### 18.1 Unit

- registry generation for all node kinds/analyzers/effects/spectrums;
- command validation and inverse/undo;
- transaction rollback;
- plan schema and dependency graph;
- builder output for each component;
- validation failure classes;
- semantic snapshot excludes binary data.

### 18.2 Integration

- text gateway JSON mode + repair;
- image gateway + asset storage;
- task manager + SSE + cancel;
- editor bridge request/response;
- history/revert.

### 18.3 E2E scenarios

1. Basic visualizer: background + artwork + circular spectrum.
2. Complex EDM: multiple layers, effects, audio-reactive automations.
3. Conversational edit: change size/color/position without touching unrelated layers.
4. Generate image → import → render → save/reopen.
5. Reference screenshot reconstruction with approximation disclosure.
6. Unsupported feature request → graceful explanation, no fake command.
7. Cancel during image generation → no partial composition.
8. Failed agent/asset request → rollback, clear error, retry.
9. Undo AI build → exact previous composition.
10. Save/open/export regression.

### 18.4 Regression

Existing templates, projects, rendering, spectrums, automations, export, save/load, keyboard shortcuts and editor interactions must continue to work.

**Deliverable:** automated coverage for every acceptance criterion, plus a manual UI pass for the new layout.

---

## 19. Phased action plan

### Phase 0 — Contracts and fixtures (this document)

- [ ] **AIS-001** Approve this document and the confirmed decisions.
- [x] **AIS-002** Freeze `registry-types.ts` schema v1.
- [x] **AIS-003** Freeze `command-types.ts` schema v1.
- [x] **AIS-004** Freeze `CompositionPlan` schema v1.
- [ ] **AIS-005** Add fixtures: one basic project, one complex project, one reference screenshot, one audio track.
- **Deliverable:** reviewed contracts and fixtures committed before code.

### Phase 1 — Editor foundation

- [x] **AIS-101** Update `sync-vizzy.mjs` to preserve `src/ai` and link `src/ai/ai.css`.
- [x] **AIS-102** Add `src/ai/registry-types.ts`.
- [x] **AIS-103** Add `src/ai/capabilities.ts` and build the registry.
- [x] **AIS-104** Add `src/ai/command-types.ts`.
- [x] **AIS-105** Add grouped undo transaction support (`HistoryTransaction`).
- [x] **AIS-106** Implement project/layer/node commands.
- [x] **AIS-107** Implement effect/analyzer/automation commands.
- [x] **AIS-108** Implement `asset.import` and stable asset URLs.
- [x] **AIS-109** Implement preflight/post-validation and rollback.
- [x] **AIS-110** Add `src/ai/bridge.ts` and host bridge messages.
- [x] **AIS-111** Add host IPC/preload/types for capabilities/snapshot/apply/validate.
- [x] **AIS-112** Add registry + command unit tests.
- [x] **AIS-113** Add E2E apply/undo/save-open tests.
- [x] **AIS-114** Update parity check and `UPSTREAM.md`.
- **Deliverable:** a transactional, validated AI command surface with registry and undo, testable without the AI backend.

### Phase 2 — AI panel and backend shell

- [x] **AIS-201** Add the new editor layout (left column full height; timeline spans preview + inspector).
- [x] **AIS-202** Add `#ai-panel` shell: header, transcript, progress, composer.
- [x] **AIS-203** Add host-mediated AI client (`window.camxoraVizzy.ai`) and SSE subscription.
- [x] **AIS-204** Add backend `ai/studio` package skeleton and task models.
- [x] **AIS-205** Add migrations for sessions/tasks/events/assets/changes.
- [x] **AIS-206** Add endpoint stubs with auth and error envelopes.
- [x] **AIS-207** Wire generate/modify/cancel/progress end to end with a fake planner.
- [x] **AIS-208** Add UI tests for layout, progress, cancel, undo.
- **Deliverable:** the AI panel is visible inside the editor, talks to the backend through the host, and streams real stage events.

### Phase 3 — Prompt to composition

- [x] **AIS-301** Prompt-understanding/design call with JSON schema.
- [x] **AIS-302** Composition-design blueprint.
- [x] **AIS-303** Planner + dependency graph.
- [x] **AIS-304** Layer/background/hero builders.
- [x] **AIS-305** Spectrum builder (native types/presets only).
- [x] **AIS-306** Effects/analyzer/automation builders.
- [x] **AIS-307** Validation + QA retry.
- [x] **AIS-308** Live stage application in the editor.
- [x] **AIS-309** Scenario 1/2 E2E.
- [x] **AIS-310** Cost/telemetry and limits.
- **Deliverable:** prompt → live, editable composition with no assets yet.

### Phase 4 — Image assets

- [x] **AIS-401** Studio image operation/pricing.
- [x] **AIS-402** Image agent prompts/aspect/resolution.
- [x] **AIS-403** Asset storage + host download + stable URL.
- [x] **AIS-404** Asset import and Media panel integration.
- [x] **AIS-405** Dedupe/reuse/cost/retry.
- [x] **AIS-406** Transparency capability.
- [x] **AIS-407** Scenario 4 E2E.
- **Deliverable:** generated images become independent, editable project assets.

### Phase 5 — Audio intelligence

- [x] **AIS-501** `audio.status` and audio dependency checks.
- [x] **AIS-502** Bass/mid/treble/overall analyzer presets.
- [x] **AIS-503** Audio-impact automation builder.
- [x] **AIS-504** Keyframe/math automation builder.
- [x] **AIS-505** Audio-reactive validation.
- [x] **AIS-506** Scenario 2 audio E2E.
- **Deliverable:** generated compositions react to the loaded track and explain limits honestly.

### Phase 6 — Conversational editing

- [x] **AIS-601** Semantic snapshot serializer.
- [x] **AIS-602** Incremental modify plans.
- [x] **AIS-603** Change history + revert.
- [x] **AIS-604** Selection-scoped prompts.
- [x] **AIS-605** Scenario 3 E2E.
- **Deliverable:** continuous chat editing without unrelated regeneration.

### Phase 7 — Reference recreation

- [x] **AIS-701** Vision/multimodal provider adapter.
- [x] **AIS-702** Reference analysis → blueprint.
- [x] **AIS-703** Nearest-template retrieval (optional embeddings).
- [x] **AIS-704** Approximation disclosure.
- [x] **AIS-705** Scenario 5 E2E.
- **Deliverable:** screenshot → editable approximation, clearly labelled.

### Phase 8 — Hardening

- [x] **AIS-801** Performance budgets and render probe.
- [x] **AIS-802** Security review and prompt-injection tests.
- [x] **AIS-803** Full regression suite.
- [x] **AIS-804** Operator docs, cost controls, release notes.
- **Deliverable:** production-ready initial release.

---

## 20. Acceptance criteria

### Editor foundation

- AI uses the existing editor and renderer.
- No duplicate composition format or rendering engine.
- Existing projects/templates remain compatible.
- Generated projects use native layers/effects/spectrums/analysers/automations.
- AI code survives `vizzy:sync` and parity checks.

### Generation

- User can submit a natural-language prompt inside the editor.
- AI reads the generated capability registry.
- AI produces a validated plan.
- AI creates native layers, effects, spectrums, analysers and automations.
- The preview updates live while stages apply.
- The whole build is one undoable transaction.

### Images

- Missing assets are identified automatically.
- Images are generated through the existing provider abstraction.
- Assets are independent files with stable URLs.
- Assets appear in the Media panel and remain editable.
- Reopen/save keeps them rendering.

### Audio

- Supported analyzers are configured.
- Audio-reactive automations reference valid analyzers/properties.
- Audio dependency is validated; no inert audio-reactive composition passes silently.

### Conversation

- Existing compositions can be edited by prompt.
- Unrelated components are preserved.
- Changes are undoable/revertible.
- Composition context is maintained across turns.

### Reliability

- Tasks are monitorable and cancellable.
- Failed operations roll back.
- Invalid compositions cannot be committed.
- The editor remains responsive.

---

## 21. Risks and open decisions

| Risk / decision | Mitigation / owner decision needed |
|---|---|
| `src/ai` preservation changes the vendoring contract | Document and test sync; parity ignores AI paths |
| In-editor layout changes may affect layout presets | Layout 1 is the AI workspace; others collapse the panel |
| LLM token cost for large registries | Registry digest + server-side validation; full registry never sent in full |
| Image generation cost/latency | Per-session caps, dedupe, parallel asset stage, cancel |
| Audio-reactive compositions fail without audio | Require/ask for a track; validation warning |
| Reference recreation overpromises | Explicit approximation disclosure; vision is best-effort |
| Undo of an old AI change is ambiguous | Revert as a new compensating transaction, not history jump |
| Provider transparency support varies | Capability metadata; no alpha promise without provider support |
| Shader generation can break rendering | Validate compile; keep shader generation out of initial release |
| Project/asset size growth | Stable asset files + size limits; no base64 in snapshots |

---

## 22. Definition of done for the first usable release

1. The AI panel is inside the editor, with the new layout and live preview.
2. A prompt can create a native, editable visualizer with a background, artwork and spectrum.
3. Generated images are independent assets and survive save/reopen.
4. Audio-reactive automations are valid and actually move with a loaded track.
5. A follow-up prompt can change one component without rebuilding the rest.
6. Every AI build is one undo step; failed builds leave the project unchanged.
7. The editor, existing templates, export and save/load still pass regression.
8. The capability registry and command API are the only paths used by AI.

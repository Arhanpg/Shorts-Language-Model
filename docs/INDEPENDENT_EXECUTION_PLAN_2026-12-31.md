# Shorts-Language-Model — independent execution and Boss handoff plan

**Date:** 31 December 2026  
**Repository purpose:** Canonical multimodal short-form media intelligence worker. Produces reproducible timestamped features, not viral predictions without held-out evidence.

**Plan status:** execution crosswalk only. It does not mark any phase implemented or tested. Existing phase plans remain canonical.

## Canonical phase source

docs/ROADMAP.md (Phases 0–8), docs/GLOBAL_MASTER_PLAN.md, docs/FEATURE_EXTRACTION_SPEC.md, docs/DATA_AND_COMPLIANCE.md, docs/MODEL_AND_TRAINING.md.

## Dependencies and consumers

**Upstream dependencies:** ClipTransit or owner-supplied/licensed media; rights/evidence contracts; Reverse-Engineering-Output- for large artifacts.

**Downstream consumers:** ShortsLM-Personal-Features, Youtube-Agent, Instagram-Agent, Video-Editor-Agent, Marketing-Reels, Boss-Agent.

## Repository-specific phase execution

### Phase 0 — source/environment/license audit

Map current analyzers, VidTrace adapters, model weights, discovery/acquisition and actual CUDA/runtime; preserve working code and verify licenses.

**Exit gate:** pinned environment and model/data/license ledger.

### Phase 1 — P0 media timeline/manifest

Validate input, FFprobe streams, preserve PTS/timebase, decode-once pipeline and canonical missingness/provenance schema.

**Exit gate:** authorized golden-video smoke tests yield valid, reproducible timelines.

### Phase 2 — P0 ASR/OCR/audio/temporal baseline

Benchmark current ASR vs one candidate; validate Indic/code-switching/no-speech, OCR scripts, audio metrics, cuts/motion and performance.

**Exit gate:** measured quality and runtime report; baseline defaults selected from evidence.

### Phase 3 — P1 action/pose/object/editing

Add one pose/object model at a time; anonymous video-local tracking, general action intervals and editing taxonomy.

**Exit gate:** each added module improves held-out evaluation or is removed/deferred.

### Phase 4 — data QA and annotation

Rights checks, exact/perceptual deduplication, creator/time splits, manual labels and gold holdout.

**Exit gate:** dataset coverage, leakage and annotation agreement are measured.

### Phase 5 — frozen deterministic/ML baselines

Run single-modality and multimodal baselines, compare deterministic features and structured models; publish ablations.

**Exit gate:** reproducible benchmark and calibrated task-specific metrics.

### Phase 6 — task-specific training

Only fine-tune compact models after rights-cleared data, quality labels and measurable baseline gaps exist.

**Exit gate:** training improves held-out metrics and remains reproducible; no train-from-scratch assumption.

### Phases 7–8 — optional reasoning, deployment and scale

Add opt-in external reasoning only where rights permit; implement local API/CLI, artifact manifests, resource scheduling and operational monitoring.

**Exit gate:** local and cloud resource profiles, latency/cost, quality and failure behavior are recorded.

### Phase 9 — Boss worker adapter

Expose analyze/status/events/cancel with input ArtifactRef, time-range/profile options, model/extractor versions and result feature bundle refs.

**Exit gate:** time-aligned feature schema and golden-media contract tests pass; 4 GB VRAM constraints are enforced.

## Architecture locks and non-goals

No unauthorized media intake. PTS, semantic missingness and provenance are mandatory. RTX 3050 4 GB requires sequential model loading/scheduling. Do not claim virality or accuracy without evaluation.

## Standalone release gate

Before this repository is marked independently usable, demonstrate a clean checkout install/build, documented launch/stop/configuration, domain workflow without Boss, versioned interfaces, appropriate negative/failure/cancel tests, security/rights review, and a reproducible operator runbook. Retain the exact command output and commit SHA.

## Boss handoff gate

Do not integrate before a versioned service/capability manifest, health/readiness, bounded execute/status/events/cancel, idempotency/deadline/error semantics, side-effect/approval declarations, rights-aware ArtifactRef/EvidenceRef outputs, passing shared contract tests and standalone operating documentation are available. A local library/CLI adapter is valid when a network service is unnecessary.

**First recommended task:** Audit actual CLI/runtime and run one 10-video authorized golden set through PTS manifest + ASR/OCR baseline before introducing new models.

## Phase tracking

Use NOT STARTED, IN PROGRESS, BLOCKED, PASS or FAIL. PASS requires commit SHA, exact tests, environment versions and stored evidence. Do not treat this plan as completion evidence.


## SkillPack and future architecture references

- [Repository phase SkillPack](../skill-packs/phase-skill-pack.v1.json)
- [Append-only post-roadmap architecture extensions](POST_ROADMAP_ARCHITECTURE_EXTENSIONS_2027.md)
- [Central skill adoption and governance programme](https://github.com/Arhanpg/Skills.md-/blob/main/docs/SKILL_ADOPTION_AND_PHASE_EXTENSION_2026-12-31.md)

The SkillPack is a phase-selection overlay, not proof of runtime skill loading or callable capability readiness. Preserve the canonical phase numbering above.

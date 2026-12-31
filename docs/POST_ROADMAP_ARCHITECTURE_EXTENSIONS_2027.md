# Shorts-Language-Model — post-roadmap architecture extensions (2027)

**Status:** PROPOSED, append-only architecture horizon.  
**Current canonical roadmap:** the repository's existing roadmap and `docs/INDEPENDENT_EXECUTION_PLAN_2026-12-31.md`.  
**Current programme scope:** Multimodal short-form media intelligence worker.

## 1. Preservation rule

Do not renumber, delete, reorder or silently redefine any existing phase. The additions below are proposed after the current canonical phase sequence (ending at Phase 9 where numbered) and must be approved as the next roadmap increment before implementation. They do not mark any phase complete. Existing architecture decisions remain binding unless changed through a new ADR with evidence and owner approval.

The companion `skill-packs/phase-skill-pack.v1.json` is a workflow overlay. Its `PHASE_AUDIT`, `PHASE_DESIGN`, `PHASE_IMPLEMENTATION`, `PHASE_VERIFICATION`, `PHASE_RELEASE` and `BOSS_HANDOFF_READINESS` identifiers are lifecycle steps, not replacements for these numeric phases.

## 2. Proposed append-only horizon

### Phase 10 — Canonical timeline and media identity

Standardize media identity, PTS/timebase, frame/audio intervals, decode metadata and missingness across every extraction output.

**Exit evidence:** versioned design/contract where relevant, implementation or governance artifact, positive and negative tests, failure/recovery checks, exact commit and reproducible verification record.

### Phase 11 — Rights-aware dataset and lineage

Bind media and derivative features to operation-scoped rights, source hashes, model-training eligibility, retention and dataset split provenance.

**Exit evidence:** versioned design/contract where relevant, implementation or governance artifact, positive and negative tests, failure/recovery checks, exact commit and reproducible verification record.

### Phase 12 — Evaluation and uncertainty framework

Add frozen held-out creator/time splits, per-task metrics, calibration, OOD detection, confidence and error taxonomy before ranking or generation claims.

**Exit evidence:** versioned design/contract where relevant, implementation or governance artifact, positive and negative tests, failure/recovery checks, exact commit and reproducible verification record.

### Phase 13 — Resource-aware inference pipeline

Schedule decode, ASR, OCR, vision and GPU work using measured CPU/GPU/VRAM, batch limits, cache identity and back-pressure; avoid duplicate processing with VidTrace.

**Exit evidence:** versioned design/contract where relevant, implementation or governance artifact, positive and negative tests, failure/recovery checks, exact commit and reproducible verification record.

### Phase 14 — Monitoring and model lifecycle

Track data drift, extractor versions, model performance, throughput, failure rates, latency and cost; require re-evaluation before model promotion.

**Exit evidence:** versioned design/contract where relevant, implementation or governance artifact, positive and negative tests, failure/recovery checks, exact commit and reproducible verification record.

### Phase 15 — Boss worker adapter

Expose a bounded feature-extraction worker with manifests, health, progress, cancellation and artifact refs. No unsupported virality-prediction claims.

**Exit evidence:** versioned design/contract where relevant, implementation or governance artifact, positive and negative tests, failure/recovery checks, exact commit and reproducible verification record.

## 3. Execution protocol

For each proposed phase:
1. Audit the latest commit, canonical roadmap, source tree and actual test/runtime evidence.
2. Confirm prerequisites, phase scope, ownership and compatibility impact.
3. Load required skills from the local SkillPack and verify the exact SkillManifest version and owner path.
4. Design the change and acceptance matrix before implementation.
5. Implement in the repository's existing architecture; avoid adding a new service when a library, CLI, schema or worker is sufficient.
6. Run unit, integration, contract, negative, security/rights, cancellation/recovery and domain evaluation tests appropriate to the change.
7. Update status, architecture decisions, migration/rollback, runbooks and evidence.
8. Evaluate Boss readiness separately. A successful standalone phase does not imply `BOSS_READY`.

## 4. Release and stop conditions

A phase remains `PLANNED` until the owner approves it. It can become `PASS` only with the exact commit SHA, environment/toolchain, test commands, outputs and retained evidence. Stop on an unresolved authorization/rights issue, schema incompatibility, destructive migration without rollback, unbounded retry/resource use, missing approval, or a material regression.

**No automatic deployment, publication, spend, merge or destructive data action is authorized by this proposal.**

## 5. Relationship to ecosystem architecture

Use the shared SkillManifest and SkillPack definitions in [New-Architecture-](https://github.com/Arhanpg/New-Architecture-/tree/main/schemas/skills/v1), the shared domain contracts in [schemas/ecosystem/v1](https://github.com/Arhanpg/New-Architecture-/tree/main/schemas/ecosystem/v1), and the ecosystem adoption guide in [Skills.md-](https://github.com/Arhanpg/Skills.md-/blob/main/docs/SKILL_ADOPTION_AND_PHASE_EXTENSION_2026-12-31.md). Keep this repository's domain algorithms and data authoritative here; Boss only orchestrates the verified interface.



## 6. Public social-video evidence and MoneyPrinterTurbo media pipeline extension (proposed)

MoneyPrinterTurbo shows a production chain that depends on scene-aligned scripts, footage, voice, subtitles and validated renders. Monid's public social offering lists search/detail/comment/transcript endpoint families across platforms; its universal extraction method is not disclosed and must be treated as provider-specific. Use only licensed/authorized media and transcript datasets.

### Shorts-Language-Model phases 16–21 (append-only)
- **Phase 16:** Define a rights-aware ingestion specification for public video metadata, captions/transcripts and permitted media references.
- **Phase 17:** Normalize transcripts, language tags, timestamps, source IDs and observed-at metadata into training/evaluation records.
- **Phase 18:** Build leakage-resistant scene/transcript/engagement datasets with content hashes, source lineage, deduplication and time-based splits.
- **Phase 19:** Evaluate hook/scene relevance, transcript alignment, subtitle density, visual coverage and narrative structure with human-labelled slices.
- **Phase 20:** Compare model-generated topic/format summaries with evidence-backed labels; calibrate confidence and disclose sampling bias.
- **Phase 21:** Establish dataset refresh, deletion/retention, consent/rights audits, drift detection and repeatable benchmark reports.

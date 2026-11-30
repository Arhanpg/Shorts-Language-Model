# ShortsLM Feature Engine v4 — implementation plan

## Why v4
The November 2026 feature-extraction architecture review identifies three gaps: missing visual/motion/music semantics; oversized raw per-frame JSON; and brittle PaddlePaddle-based OCR setup. It proposes archetype-routed extraction, deterministic cross-modal physics, and dual-tier output: archival Parquet plus compact SFDL event graphs.

The report's 469-token example, 161.7x compression, 41.6% runtime reduction, and 20K-clip cost are modeled targets, not measured results from this implementation. The byte audit described in the report covers 18 Instagram feature JSON records.

## Decisions
1. Keep v3 analyzer and historical feature records readable. v4 is additive and versioned; never rewrite historical output in place.
2. Establish deterministic, dependency-light triage and physics before heavyweight models.
3. Every modality reports availability, status, extractor identity, revision and warnings. Missing output is null/unavailable, never a fabricated zero or caption.
4. Route softly across talking-head, motivational/speech-over-music, dance/music, visual montage, and text/meme archetypes; preserve mixed probabilities.
5. Keep numeric observations in Arrow/Parquet (Tier A); produce compact shot/event-aligned SFDL text/JSONL (Tier B).
6. SQLite WAL records resumable stage state keyed by media SHA-256, stage, extractor revision and config hash.
7. Keep rights gates separate: media analysis, temporary processing, artifact retention and model-training rights are distinct capabilities. Default training readiness is NOT_READY.
8. Heavy models are optional extras, individually pinned and capability-probed. No lane is marked complete when a model is missing.

## Delivery sequence
### P0 — contracts and reliable baseline
- Stable v4 event and feature schema with per-feature confidence/status/provenance.
- Low-cost media triage: ffprobe metadata, sampled-frame histogram cut candidates, edge-density proxy, and audio RMS. These are explicitly proxies, not neural speech, OCR, shot, or person detectors.
- Soft archetype router with transparent rules and routing reasons.
- Deterministic 0–3s hook metrics, cut/beat synchrony utility, OCR temporal-track collapse, platform safe-zone geometry and transcript/OCR overlap utility.
- SQLite WAL stage ledger with content/config-keyed resume.
- Tier A Parquet writer and Tier B compact SFDL compiler.
- Colab entry point with persistent Drive state, anonymous repository downloader, local artifact persistence before upload, and strict completion-after-push semantics.

### P1 — robust audio
- Speech gate with fail-open behavior and false-positive accounting.
- ASR hallucination defences and language/script/code-switch metadata; compare Whisper with Indic models on a human-reviewed Hinglish/Indic set.
- Conditional vocal separation, beat/downbeat, music structure, CLAP mood and vocal prosody only after model licensing, dependency and pilot gates.

### P2 — advanced vision
- Shot-aware frame selection; OCR track association; pose, camera flow, technical/aesthetic quality; budgeted VLM scene captions.
- Model outputs require model ID/revision, frame timestamp, confidence and QA status.

### P3 — dataset/learning layer
- Creator-disjoint splits, platform/creator normalization, publication-maturity windows, pairwise supervision and leakage audits.
- Use the LLM for qualitative timestamped critique; use a separate regression/ranking head over pooled embeddings plus Tier A scalars for continuous engagement prediction.

## Exit gates
- Unit tests for schema, route probabilities, time bounds, OCR association, safe zones, physics, Parquet round-trip and interrupted/resumed stage execution.
- Stratified pilot by archetype/platform/language; report measured p50/p95 latency, failures, payload bytes, actual target-tokenizer counts and peak GPU memory.
- Human review for ASR/OCR/captions and an item-level training-rights audit before large-scale training.

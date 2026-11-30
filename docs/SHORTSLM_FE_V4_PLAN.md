# ShortsLM Feature Engine v4 — implementation plan

## Why v4
The November 2026 feature-extraction architecture review identifies three gaps: missing visual/motion/music semantics; oversized raw per-frame JSON; and brittle PaddlePaddle-based OCR setup. It proposes archetype-routed extraction, deterministic cross-modal physics, and dual-tier output: archival Parquet plus compact SFDL event graphs.

The report's 469-token example, 161.7x compression, 41.6% runtime reduction, and 20K-clip cost are modeled targets, not measured results from this implementation. The byte audit described in the report covers 18 Instagram feature JSON records.

## Decisions
1. Keep v3 analyzer and historical feature records readable. v4 is additive and versioned; never rewrite historical output in place.
2. Establish deterministic triage and physics before heavyweight models.
3. Every modality reports availability, status, extractor identity, revision and warnings. Missing output is null/unavailable, never a fabricated zero or caption.
4. Route softly across talking-head, motivational/speech-over-music, dance/music, visual montage, and text/meme archetypes; preserve mixed probabilities.
5. Keep numeric observations in Arrow/Parquet (Tier A); produce compact shot/event-aligned SFDL text/JSONL (Tier B).
6. SQLite WAL records resumable stage state keyed by media SHA-256, stage, extractor revision and config hash.
7. Keep rights gates separate: media analysis, temporary processing, artifact retention and model-training rights are distinct capabilities. Default training readiness is NOT_READY.
8. Heavy models are optional extras, individually pinned and capability-probed. No lane is marked complete when a model is missing.

## Delivery sequence
### P0 — multimodal baseline and durable outputs (this PR)
- Stable v4 event and feature schema with confidence/status/provenance.
- Low-cost triage: ffprobe metadata, sampled-frame histogram cut candidates and edge-density proxy. These are explicitly not neural shot/text/person detectors.
- Reuse the repository's existing isolated Faster-Whisper/VidTrace ASR path, including VAD retry, segment diagnostics and timeout. Clip any segment/word timestamp beyond the video duration before event compilation; preserve warnings.
- Reuse existing librosa acoustic descriptors and beat/onset candidates as a clearly labeled baseline. Compute deterministic 0–3s hook features and cut-to-beat synchronization metrics.
- Soft archetype router with transparent rules. Return unknown when semantic speech/music/person probes are unavailable.
- OCR temporal-track collapse, platform safe-zone geometry and transcript/OCR overlap utilities are implemented as tested components; a provider-backed OCR lane is not enabled in this P0 notebook.
- SQLite WAL stage ledger with content/config-keyed resume.
- Tier A Parquet numeric observations and Tier B compact SFDL prompt/event graph. The Tier B artifact does not duplicate the full feature record.
- Colab entry point with persistent Drive state, anonymous repository downloader, local artifact persistence before upload, and strict completion-after-push semantics.

### P1 — audio quality and Indic coverage
- Evaluate ASR segment QA and non-speech hallucinations on human-reviewed dance/instrumental clips.
- Add a speech/music classifier and language/script/code-switch metadata; compare Whisper with Indic models on a reviewed Hinglish/Indic set.
- Conditional vocal separation, Beat This!/downbeat and music structure, CLAP mood and vocal prosody only after model licensing, dependency and pilot gates.

### P2 — advanced vision and wave batching
- Integrate RapidOCR ONNX with OCR track association; validate Indic scripts on human-reviewed frames.
- Add shot-aware frame selection, pose, camera flow, technical/aesthetic quality and budgeted VLM scene captions.
- Batch models in waves with explicit VRAM eviction; retain SQLite content/config-keyed stage artifacts.
- Model outputs require model ID/revision, frame timestamp, confidence and QA status.

### P3 — dataset/learning layer
- Creator-disjoint splits, platform/creator normalization, publication-maturity windows, pairwise supervision and leakage audits.
- Use the LLM for qualitative timestamped critique; use a separate regression/ranking head over pooled embeddings plus Tier A scalars for continuous engagement prediction.

## Exit gates
- Unit tests for schema, route probabilities, time bounds, OCR association, safe zones, physics, Parquet round-trip and interrupted/resumed stage execution.
- Stratified pilot by archetype/platform/language; report measured p50/p95 latency, failures, payload bytes, actual target-tokenizer counts and peak GPU memory.
- Human review for ASR/OCR/captions and an item-level training-rights audit before large-scale training.

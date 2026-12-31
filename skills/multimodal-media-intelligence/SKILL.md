---
name: multimodal-media-intelligence
description: Process authorized short-form media into reproducible PTS-aligned audio, transcript, OCR, visual, scene and motion evidence with explicit missingness, rights, resource budgets and quality evaluation.
---

# Multimodal Media Intelligence

## Purpose
Produce time-aligned evidence from media that the user owns or is authorized to process. This is a media-understanding capability, not an unrestricted downloader or viral-prediction service.

## When to use
Use when extracting or validating media metadata, ASR/VAD, OCR, scene boundaries, audio features, temporal events or multimodal feature bundles. Do not use on media without operation-specific processing permission; public visibility is not a processing licence.

## Inputs and preflight
Require a versioned ArtifactRef or authorized local input, RightsEnvelope, content hash, source metadata, duration/stream metadata, retention class and requested processing profile. Resolve source and target rights separately for extraction, storage, external model processing, training, generation conditioning and publication. Check actual ffmpeg/ffprobe/model/tool availability and license before use.

## Processing workflow
1. Verify source hash, MIME/container, stream integrity, duration, frame rate/VFR and timebase.
2. Preserve original media immutable. Build a media manifest with PTS/timebase, streams, codec, audio presence, rotation and decode warnings.
3. Decode once where practical; reuse a canonical timeline rather than repeating ASR/OCR in downstream workers.
4. Run VAD and one selected ASR path; preserve raw transcript, normalized text, language probability, timestamps, model/version and uncertainty.
5. Apply adaptive frame sampling with explicit budget; record source PTS and sampler config.
6. Run OCR on sampled frames with language/script, bounding box, confidence and timestamp.
7. Add deterministic audio, shot and motion features before introducing heavier models.
8. Represent each output as typed TimelineEvent/FeatureBundle with evidence refs, extractor/config versions, confidence and semantic missingness.
9. Cache by input hash + extractor version/config. Make stages resumable and idempotent.
10. Generate quality and resource report; keep pseudo-labels separate from human-corrected/gold labels.

## Missingness and claims
Distinguish ABSENT_IN_MEDIA, NOT_APPLICABLE, UNAVAILABLE_FROM_SOURCE, PERMISSION_DENIED, EXTRACTION_FAILED, BELOW_CONFIDENCE_THRESHOLD and NOT_YET_PROCESSED. Missing modality is never zero. High-level event labels remain hypotheses unless supported by time-aligned evidence or human annotation.

## Hardware and cost
Measure actual CPU/GPU, RAM/VRAM, model load, real-time factor, throughput and cost per accepted hour. On 4 GB VRAM, serialize large inference tasks and release models between stages. Do not infer runtime memory from checkpoint file size. Cloud reasoning is opt-in, rights-approved and budget-capped.

## Verification
Test VFR, non-zero timebase, rotated/corrupt media, no audio, multiple audio streams, multilingual/code-switching, noisy audio, silent speech, OCR script mismatch, duplicate frames, missing model, GPU unavailable, cancellation, timeout, partial output, rights expiry and hash mismatch. Evaluate ASR/OCR/scene/timeline quality against human labels; report per-language and per-modality metrics.

## Deliverables
Input rights/hash manifest, PTS media manifest, timestamped events, transcript/OCR artifacts, feature bundle, extractor versions, missingness report, resource profile, quality metrics and limitations.

## Future skill architecture phases
Add SkillManifest/SkillPack entries for P0 baseline, P1 advanced perception and P2 research extensions; share one canonical timeline with VidTrace and ASR adapters. Publish a Boss worker capability only after golden-corpus and resource gates pass.

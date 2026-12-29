# Shorts-Language-Model: multimodal content intelligence and model selection

**Status:** extension to existing pipeline; preserve current Python/SQLite, discovery catalogue, PTS timeline and model-training gates.

## 1. Correct system role

ShortsLM is the multimodal analysis and feature pipeline for authorized/owned media. It is not the publisher, business decision maker or a guaranteed virality predictor. Discovery metadata does not authorize audiovisual copying. Keep item-level rights and platform-policy checks ahead of all acquisition and processing. Use user-supplied/licensed media as the default dataset.

## 2. Five multimodal architecture candidates

| Candidate | Architecture | Strength | Limitation |
|---|---|---|---|
| V1 transcript-only | ASR/VAD + text structure | Low cost, multilingual dialogue analysis | Misses visual edits, text overlays, movement and sound design |
| V2 audio/visual independent lanes | ASR, audio descriptors, OCR, shot changes, motion and frame features with timestamps | More explanatory features than text alone | Fusion and missingness become complex |
| V3 unified multimodal VLM | One VLM receives frames/audio/transcript and emits structured description | Rich cross-modal reasoning | High cost, hallucinations, temporal coarseness and GPU limits |
| V4 temporal event graph | PTS-aligned entities, shots, text, audio events, actions and transitions | Better shot retrieval and narrative chronology | Annotation/indexing cost; poor labels produce misleading graphs |
| V5 staged hybrid evidence timeline | Decode once -> audio and visual lanes -> deterministic fusion -> optional VLM -> temporal graph only when justified | Reuses current implementation and scales incrementally | Requires strict schema and evaluation gates |

**Provisional choice:** V5. The current architecture already aligns with this direction; do not replace working code with a large collection of new models.

## 3. Five model-inference strategies

1. Deterministic signals/rules and CPU preprocessing.
2. Classical ML on structured features (CatBoost/LightGBM) with owned labels.
3. Compact local embeddings/classifiers on the RTX 3050 in sequential GPU slots.
4. One approved cloud vision/language call for ambiguous selected clips only.
5. Fine-tuned compact task model, only after sufficient rights-cleared labels and a frozen holdout.

Use the lowest tier that meets the quality criterion. No foundation model training from scratch on the laptop. QLoRA or fine-tuning is an experiment only after dataset/license/label audit and cloud capacity planning.

## 4. Time-aligned feature schema

Every event must include media hash, source/right grant, stream index, PTS start/end, wall-time mapping if known, modality, feature name, payload, confidence, quality status, missingness reason, extractor/model/version and output hash. Store time in rational/PTS representation where possible; do not silently convert variable-frame-rate video into assumed fixed frame times.

Lanes:
- Audio: sample rate/channels, VAD, ASR segments, language, punctuation, speaker labels only when reliable, loudness, music/SFX candidates, silence and speech/music overlap.
- Visual: source frame PTS, scene/shot boundaries, OCR regions, caption density, crop/safe zones, motion/change, pose/action only with a validated task.
- Text/context: title/caption when permitted, script beat, on-screen words, creator-supplied notes.
- Fusion: beat-level alignment, mismatch/uncertainty flags, event continuity and evidence references.

## 5. Dataset and learning safeguards

Keep separate datasets for creative understanding and engagement modelling. Split by creator/channel/series/source and time. Never split adjacent frames of one clip across train and test. Record ownership/license, consent, deletion rights, geography/language, metric definition and collection method. Exclude public-observation-only material from fine-tuning and generation conditioning.

Baseline model progression: deterministic rubric; logistic/linear or tree models; embeddings; compact fine-tuning. Compare to current CatBoost baseline where applicable. A deep model wins only if it improves preregistered held-out quality/calibration and does not breach cost/latency/resource limits.

## 6. Evaluation

- ASR: WER/CER by language/noise/accent and timestamp deviation.
- OCR: character/word accuracy by language/font/background and region.
- Shot/action: temporal F1/IoU, class coverage and human verification.
- Audio: event precision/recall and false music/SFX detection.
- Fusion: event alignment error, missingness detection and evidence traceability.
- Prediction: time-split MAE/RMSE or ranking metrics, calibration and cohort drift; no "virality accuracy" label.
- Operations: clips/hour, decode time, peak RAM/VRAM, cache hits, retry rate and USD per human-accepted report.

Freeze a test corpus of owned/licensed short videos with manual timestamps and labels. Maintain separate Hindi, English, Marathi, Kannada and code-switching test strata.

## 7. GPU and throughput policy

One GPU-heavy model at a time. Benchmark model load, steady-state throughput and peak VRAM with the exact checkpoint/quantization/runtime. Use CPU for FFprobe, hashing, parsing and small features where faster overall. Cache every successful derived artifact by content hash + extractor version + settings. Cloud burst is for batch or deadline-sensitive jobs only and must record instance time, transfer and storage.

## 8. Hand-offs

Instagram-Agent/YouTube-Agent own platform permissions and acquisition policies. ShortsLM consumes only approved ArtifactRefs and emits feature-bundle manifests. ShortsLM-Personal-Features consumes approved derived features for ranking research. Video-Editor-Agent consumes timing/creative annotations, not raw platform assumptions.

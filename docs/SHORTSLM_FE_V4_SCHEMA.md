# ShortsLM-FE v4 data contract

## Record
Each clip has stable identity (`platform`, `media_id`, canonical URL), media SHA-256, duration/timebase/rotation, creator/post metadata only when lawfully available, rights capabilities, extractor manifest and deterministic run-config hash.

## Modalities
Every modality reports `status` (`complete`, `partial`, `skipped`, `failed`, `unavailable`), engine, model revision, config hash, runtime/device, warnings and evidence counts. Features carry confidence and time bounds. Unknown is not zero.

## Event graph
Events are sorted by `(start_ms, end_ms, modality, event_id)` and carry integer millisecond timestamps, type, confidence, provenance and compact payload. Events outside `[0,duration_ms]` are rejected by the compiler.

## Tier A
Arrow/Parquet stores lossless numeric observations with `media_sha256`, `stage_key`, `timestamp_ms`, `feature_name`, `value`, `confidence`, `extractor_id`, and `extractor_revision`. Embeddings remain fixed-size vectors or array columns, not arbitrary JSON keys.

## Tier B
SFDL-v4 is a compact Markdown-KV header plus tabular event lines. 400–750 tokens is an objective, not a truncation rule. Token counts must use the target model tokenizer. The compact representation retains timestamps, hook, modality availability, archetype mixture, story beats and quality warnings. Full arrays remain in Tier A.

## Training readiness
`training_readiness` defaults to `NOT_READY`. It becomes eligible only after separate gates for item-level training rights, human-reviewed quality/labels and leakage-safe split assignment. Public visibility or derived-feature availability alone does not imply training permission.

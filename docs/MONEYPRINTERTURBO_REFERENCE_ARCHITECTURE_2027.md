# Multimodal Video Understanding Integration

**Status:** PROPOSED / architecture reference only  
**Date:** 1 January 2027  
**Upstream reference:** [harry0703/MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)  
**Owner:** `Arhanpg/Shorts-Language-Model`

## 1. Purpose and ownership

Own short-video understanding and model-assisted scene/transcript/relevance evaluation where ML is justified.

This is a domain-specific adaptation of patterns observed in MoneyPrinterTurbo. It does not claim that this repository already implements these capabilities. The existing canonical roadmap, accepted phases, architecture decisions and explicit user constraints remain authoritative. This is append-only; do not renumber current phases.

## 2. What was inspected upstream

The inspected source exposes an API and Streamlit UI, typed request schemas, in-memory/Redis task managers, provider registries and adapters for LLM/TTS/stock/video generation, asset acquisition, media orchestration, MoviePy/FFmpeg rendering, subtitles/BGM, progress/history, artifact persistence, cache/billing, file-security utilities, CLI/desktop packaging and offline tests.

Representative source areas reviewed:
- `app/controllers/v1/video.py`, `app/models/schema.py`, `app/controllers/manager/`
- `app/providers/material/registry.py`, `pexels.py`, `pixabay.py`, `coverr.py`, `app/providers/tts/registry.py`, `self_hosted.py`
- `app/services/task.py`, `video.py`, `video_project.py`, `subtitle.py`, `bgm.py`, `generation_progress.py`, `task_artifacts.py`
- `app/utils/file_security.py` and upstream provider/WebUI architecture guides.

## 3. Transferable engineering patterns

- Stable provider IDs and explicit registries; provider metadata, protocol adapter, orchestration and UI remain separate.
- Typed request validation before queueing; effective settings become immutable once the task is accepted.
- Async task states, progress events, task history, provider request IDs, bounded queues, cancellation and recovery.
- Separate stock asset search, generated image/video, TTS and LLM adapters normalized into domain contracts.
- Measure actual media duration/dimensions and verify downloaded media instead of trusting provider metadata.
- Atomic artifact manifests, checksums, safe paths and preservation of the last known-good output.
- Paid-request confirmation, idempotency and reconciliation of ambiguous submissions; never blindly repeat a potentially billable request.
- Final media QA: actual decode, duration, dimensions, frame integrity, audio/subtitle quality and metadata.
- Secret-safe structured logs, TLS verification, configuration validation and bounded concurrency/resource use.

## 4. Domain-specific design to adopt

### Multimodal features
Scene/shot boundaries, representative frames, transcript alignment, audio/visual synchronization, scene-script relevance, duplicate-shot detection, visual coverage and caption timing/readability. Maintain human-labelled datasets, provenance, held-out splits and calibration. Heavy inference remains optional worker/CLI; don't assume local GPU availability or copy upstream weights.

## 5. Cross-repository contracts and boundaries

- `New-Architecture-` owns shared schemas and compatibility rules.
- `Skills.md-` owns reusable instruction packages; a skill does not prove an executable capability.
- This repository owns only its domain output and its implementation.
- `Video-Editor-Agent` owns canonical timeline rendering and revision.
- `ClipTransit` owns media transfer/staging/artifact transport.
- `Boss-Agent` owns cross-agent orchestration, policy, approvals, correlation, deadlines and final delivery.
- `Personal-SkyDive` owns local desktop/browser interaction where required; it does not override browser-first domain decisions.
- Channel agents own channel strategy, metadata and separately authorized publishing; rendering does not imply publishing permission.

Do not duplicate a canonical responsibility in a second repository. Cross-boundary work must use versioned schemas and artifact references, not copied code or raw credentials.

## 6. Implementation approach

1. Audit the actual current phase, architecture, code and tests before selecting work.
2. Append a repository-specific task to the existing roadmap; keep existing phase numbering.
3. Define schemas and provider capability contracts before implementation.
4. Implement the smallest owner-local module using the repository's chosen stack.
5. Add offline fakes and contract tests for success, malformed output, timeout, retry, cancellation, crash recovery and idempotency.
6. Test rights/provenance, path safety, secret redaction, resource limits and real media postconditions where applicable.
7. Keep live provider tests opt-in and cost-bounded; record unrun tests as pending.
8. Publish a CapabilityManifest only for a real callable capability and prove live readiness before Boss routing.

Do not copy upstream source code or vendor its dependencies wholesale. Any future code reuse requires license, dependency, security and compatibility review, with required attribution.

## 7. Acceptance criteria

- [ ] Scope fits this repository's owner boundary and existing roadmap.
- [ ] Shared contract and schema versions are documented and backward compatible.
- [ ] Provider identity is stable; unknown providers fail explicitly.
- [ ] Job states, progress, retry, cancellation and recovery are deterministic.
- [ ] Ambiguous paid submissions reconcile by original task ID.
- [ ] Rights, source attribution, provider/model terms and retention are recorded.
- [ ] Artifact hashes and safe paths are validated; writes are atomic where needed.
- [ ] Tests cover negative inputs, failures, limits, secret safety and domain quality.
- [ ] Real media postconditions are checked; API success alone is insufficient.
- [ ] No runtime readiness or Boss handoff is claimed until evidence is recorded.

## 8. Provenance

This document is an original architecture summary based on public source inspection of MoneyPrinterTurbo. No upstream source code is copied. The upstream repository license is not a blanket authorization for copying dependencies, assets, models or third-party integrations. A code-level reuse decision must be recorded separately.

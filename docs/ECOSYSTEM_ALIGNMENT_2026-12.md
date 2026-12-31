# Ecosystem integration alignment — 30 December 2026

Shorts-Language-Model should initially be an evidence-grounded short-form content intelligence and script-support system, not a custom foundation model trained before sufficient rights-cleared outcomes exist.

## Responsibility

Own multimodal analysis of permitted clips, script-beat representation, hook/retention hypotheses, structure comparisons and candidate script evaluation. Do not own platform scraping/downloading, channel-private analytics, publishing, or canonical timeline rendering.

## Data and rights gate

Each input is classified as:
- creator-owned or licensed media;
- public observation only;
- third-party media with explicit item-level permission;
- synthetic/test fixture.

The model-training flag is distinct from observation/analysis permission. Public observation-only material must never enter model training, fine-tuning or generation-conditioning corpora by default. RightsEnvelope is checked before every derivative operation.

## Analysis pipeline

For permitted local media: decode metadata and presentation timestamps → sample temporal frames → extract permitted audio/transcript and on-screen text → segment visual/narrative beats → derive observable hook features → draft a structured script-beat representation → evaluate evidence, novelty and story continuity → human review.

Do not treat transcript or frame sampling as complete perception. Store sampling strategy, timestamps, model/version and confidence. Missing audio, ambiguous speech, occluded overlays and unseen context are explicit unknowns.

## Script and story architecture

Use a structured beat model with audience promise, opening question/conflict, setup, escalation, payoff, transition, CTA (where appropriate), runtime estimate and continuity references. For recurring original cartoons, consume the canonical Story World State from the approved story-bible owner. Do not create a second conflicting canon.

Evaluate alternatives:
- single-pass LLM;
- outline → draft → critic → revision chain;
- world-state-grounded drafting with a separate verifier;
- human-selected candidate variants.

A chain of agents is not inherently better. Benchmark against a fixed brief and blind human preference.

## Training gate

No custom fine-tuning until:
1. all examples have documented rights for the intended training use;
2. target distribution and labels are representative;
3. at least a few hundred high-quality human-validated pairs exist (the report's 300–1,500 range is a planning hypothesis, not a universal threshold);
4. time/group split prevents leakage across episodes/channels/creators;
5. a measured prompt/retrieval baseline gap justifies training;
6. ablation demonstrates improvement and no material quality regression.

Start with deterministic feature extraction, retrieval and calibrated ranking. Never fine-tune from public views or unlabeled competitor scripts.

## Output

Emit versioned `script_beats`, `hook_candidate`, `analysis_report` and `rights_manifest` artifacts. Preserve source/time pointers and a reviewer decision.

## Evaluation

Measure beat segmentation, timestamp accuracy, hook-pairwise preference versus blind humans, story continuity, cultural/naturalness ratings, factual/rights leakage, revision count, cost per accepted script and performance under time-based holdouts.

## Status

This is the proposed operating direction; it does not claim a trained model, labelled corpus or production script compiler already exists.


## Independent phase execution

The repository-specific implementation sequence, upstream/downstream dependencies, standalone release gate and Boss handoff criteria are maintained in [Independent Execution Plan](INDEPENDENT_EXECUTION_PLAN_2026-12-31.md). This plan supplements the existing architecture alignment and does not mark any phase complete.

# Speech and evidence source adoption — 2 January 2027

## Source cohort
- [Hugging Face Speech-to-Speech](https://github.com/huggingface/speech-to-speech), Apache-2.0: use its VAD/STT stage separation, streaming transcript concepts and session cancellation patterns, not its full voice-agent runtime.
- [AlexsJones/LLMFit](https://github.com/AlexsJones/llmfit), MIT: use only as an indicative local-model fit method; actual benchmark hardware and latency remain measured independently.
- [Panniantong/Agent-Reach](https://github.com/Panniantong/Agent-Reach), MIT: channel adapter/session ownership pattern only; no copying session credentials or bypassing platform restrictions.
- [Soxoj/Maigret](https://github.com/soxoj/maigret), MIT: not adopted as an identity-search capability. Do not use to identify/profile private individuals.

## Existing architecture remains locked

This project continues to use the repository's non-API search/downloader toolchain and its own current acquisition ADRs. The central permissioned research skill is a policy/evidence overlay. It does not switch the project to official APIs, MCP or a different scraping provider.

## Adoption

The phase pack references central skills for speech-stage contracts, local capacity planning and evidence/permission policy. The source-derived methods are used to improve the project's own transcript and media evidence records. They are not executable capabilities and do not authorize a new provider, login, download scope, hosted model or dataset license.

## Stop and disclosure behavior

Stop on login/verification/challenge, account restriction, explicit block, 403/429 or revoked permission. No account, proxy, user-agent or backend rotation to evade access controls. Preserve the failure reason and checkpoint. Distinguish public URL discovery, metadata observation, source download and model/training use as separate permission scopes. Public counts are not reach/impressions/retention or conversion.

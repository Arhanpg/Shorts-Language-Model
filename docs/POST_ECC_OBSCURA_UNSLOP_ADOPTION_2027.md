# ECC, Obscura and Unslop Adoption — language-model

Status: proposed architecture and skill-pack adoption. This document does not assert that upstream runtime code, binaries, hooks, agents, MCP servers or providers have been installed.

## Upstream references and license boundaries

- ECC: https://github.com/affaan-m/ECC (MIT). Adapt the harness-neutral engineering patterns and skill concepts; do not claim native hook parity in every harness.
- Obscura: https://github.com/h4ckf0r0day/obscura (Apache-2.0). Treat the upstream Rust browser engine as a separate dependency to evaluate and pin, not code to paste indiscriminately into this repository.
- Unslop: https://github.com/heydamir/unslop (CC BY 4.0). Preserve attribution to Damir Sokolovsky in any copy/adaptation and retain the license notice. Create domain-specific additions here rather than silently stripping source attribution.

## Portable ECC patterns to apply in this domain

1. Research first: inspect repository, current branch, architecture, tests and contracts before planning edits.
2. Plan → test → implement → review → verify → document. Preserve a concise plan and validation evidence for substantial changes.
3. Use focused activation-based skills with YAML frontmatter, clear triggers/non-triggers, required tools, steps, examples, anti-patterns and related skills.
4. Separate skill (knowledge), agent (delegated executor), command (user action), hook (event automation) and rule (always-loaded constraint).
5. Keep shared behavior harness-neutral; adapt loading and lifecycle at the platform boundary and document capability gaps honestly.
6. Capture sanitized learning signals, verify usefulness, then promote to reviewed skills. Never promote secrets, raw transcripts or unreviewed tool output.
7. Add regression fixtures for prompt injection, malicious tool output, secrets, path traversal, destructive operations and failed verification.
8. Selectively load skills and connectors; avoid injecting every skill or MCP tool schema into every session.
9. Report changed files, tests, pass/fail outcomes, unresolved risks and rollback method.

## Obscura browser capability contract

- Lifecycle: create, attach, navigate, wait for explicit readiness, inspect, act, capture, persist, close.
- Output envelope: URL, title, HTTP status, extracted text/Markdown/links, timestamps, source ID, capture method and evidence hash.
- Context isolation: named identity, cookie/storage boundary, proxy policy, viewport/device profile and explicit retention.
- Network safety: URL parsing, private/loopback/link-local checks, redirect revalidation, DNS rebinding defense, request interception and robots/terms policy.
- Resource limits: navigation/script deadlines, body limits, per-domain concurrency, rate limits, worker recycling, process memory caps and backpressure.
- Observability: session/run IDs, navigation events, structured errors, metrics, screenshots/DOM artifacts and reproducible traces.
- Prefer supported MCP for stateful interactive browser sessions; use CLI/API for stateless extraction. Expose only least-privilege tools.

## Unslop design quality workflow (when this repo owns UI)

Inspect the real screen in a browser and record a visual audit. Define product/user, character, natural visual world, one or two rich moments and one signature detail. Then audit spacing, color, icons, copy, type, layout, details, visuals and motion. Preserve working features and information architecture. Replace generic gradients/glows, emoji decoration, fake proof, uneven spacing and excessive badges only where present. Verify responsive layouts, keyboard access, contrast and localization; apply script-specific RTL/CJK rules.

## Domain ownership

This repository authors its own domain skills, examples and tests. ECC patterns improve engineering workflow; Obscura is invoked only via an approved browser capability contract; Unslop is applied only to UI surfaces owned here. Boss-Agent may route only declared, tested CapabilityManifest entries. Do not add browser scraping/UI tasks to a domain agent without a clear need.

## Proposed roadmap extension (append-only)

- **Domain phase A — Inventory:** map current workflows, skills, agents, hooks and verification gates.
- **Domain phase B — Skills:** create focused SKILL.md units for recurring domain work, with triggers, non-triggers, input/output contracts and evaluation cases.
- **Domain phase C — Browser capability:** define allowed origins, action allowlist, identity isolation, retention, SSRF protection and timeout/resource budgets before integration.
- **Domain phase D — Quality gates:** add deterministic fixtures and evidence-based verification of domain outputs.
- **Domain phase E — Continuous learning:** turn repeated verified outcomes into reviewed skills with provenance and rollback.
- **Domain phase F — Harness adapters:** publish capability status per harness; retain one canonical skill source plus thin adapters where possible.

## Adoption gate

An item is implemented only after its source file exists, owner tests pass, security controls are exercised, and the capability manifest is updated with evidence. No API keys, personal browser profiles, session cookies or private user data belong here.

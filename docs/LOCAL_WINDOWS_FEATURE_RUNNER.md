# Local-only laptop mode (v4.1.7)

The runner now supports a local-only mode. It downloads and analyzes permitted YouTube Shorts/Instagram Reels on the Windows computer, does not resolve or validate a GitHub token, never contacts the GitHub API, and never publishes artifacts. Video-platform access is still required to acquire media.

Default durable output root:

`F:\Personal features\ShortsLM-Personal-Features\personal_pilot\Local features`

Each processed item is stored under `<output-root>\<youtube|instagram>\<media-id>\`. The folder contains the sanitized feature JSON, SFDL JSON, optional Tier-A Parquet, VLM annotation template, task-specific training JSONL views, training manifest, and `local-run-manifest.json`. Extractor stage-cache files are retained with the per-video output.

Local progress and stage checkpoints live under `<output-root>\.shortslm\`; temporary downloads and scratch files live under `<output-root>\.work\`. A URL is marked completed only after its durable output and manifest are written. Completed feature folders are never deleted by local-mode cleanup. Re-running with the same output root skips completed platform/media IDs and advances to the next uncompleted URLs. Temporary downloaded MP4s are deleted after successful extraction; source URL lists are never modified.

Start with five videos:

```powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 5 --platform all --download-workers 2 --feature-workers 1 --asr-model large-v3-turbo --device auto --ocr-device auto --local-only --reprocess-completed --retry-failed
```

After inspecting the five-video outputs, run the next 1,000 with the same command and `--limit 1000`, but **omit** `--reprocess-completed` and `--retry-failed` for normal resume behavior. Completed videos are skipped, temporarily deferred YouTube URLs are selected automatically by the next run, and permanent failures require `--retry-failed`.

Use `--reprocess-completed` only when you deliberately want to rebuild a previous result with a newer feature-engine version. This flag is needed for the original three-video pilot after upgrading to v4.1.5; otherwise the local SQLite ledger will correctly skip them as completed. Existing per-video output folders are backed up during a replacement attempt, restored if download/extraction fails, and discarded only after the new local manifest is committed.

Normal resume batch (after the pilot has been rebuilt and reviewed):

```powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 1000 --platform all --download-workers 2 --feature-workers 1 --asr-model large-v3-turbo --device auto --ocr-device auto --local-only
```

Use `--output-dir "F:\\somewhere\\else"` to override the default output root. Check progress with `shorts-lm features status --state-db "F:\\Personal features\\ShortsLM-Personal-Features\\personal_pilot\\Local features\\.shortslm\\local_features_v4_1_4.sqlite3"`.

**Rights and training:** public accessibility does not grant permission to download, retain, redistribute, or use media for model training. The runner records rights as not assessed unless supported metadata says otherwise. Training views remain ineligible until permission and human-review gates are satisfied. Follow applicable platform terms, creator permissions, and local law.

---

# Local Windows ShortsLM Feature Extraction (v4.1.4)

This is the native Windows CLI runner for the discovered YouTube Shorts and Instagram Reels URL lists. It does not use Google Colab.

## v4.1.7 quality and throughput improvements

The local runner now enables a **persistent ASR worker** for batch extraction. Faster-Whisper/VidTrace model initialization is reused across clips in one run; requests to the warm worker are serialized, while video download, decoding, visual analysis and audio analysis continue in bounded parallel workers. The configured ASR timeout still applies. If the worker hangs or crashes, it is terminated and rebuilt for the next clip. The worker is released when the local runner exits.

PaddleOCR now uses one process-wide cache (up to four language/device configurations) instead of loading a separate model in each feature-worker thread. PaddleOCR prediction is serialized because mutable predictor instances should not be assumed thread-safe. Other feature stages remain parallel. On a 4 GB RTX 3050, the recommended automatic device policy remains ASR on CUDA and OCR on CPU.

Visual sampling targets 2 frames/second with a maximum of 180 frames. Its interval adapts to clip duration so the sample spans the full video rather than stopping after the opening 48 seconds. The probe also records low-resolution Farneback optical-flow motion proxies and frame-level sharpness, luminance and contrast summaries. Histogram cuts remain candidate events, not ground-truth scene boundaries; the run report records the actual sampling rate. `person_ratio` remains unavailable; this change does not add a person detector, pose estimator, VLM, music mood classifier or source-separation model.

Local training JSONL files stay once under `training_views/`; they are no longer copied a second time into the clip root. The root contains the canonical feature/SFDL/Parquet/annotation artifacts and local manifest. Source MP4s are deleted after extraction.

## YouTube anonymous access and rate limiting

The downloader serializes YouTube extractor sessions and uses yt-dlp's request/download pacing (0.75 seconds between extraction requests and a random 5–10 second pre-download interval). Instagram downloads remain eligible to run concurrently. This deliberately trades some raw request speed for fewer guest-session rate-limit failures. yt-dlp's current extractor guidance recommends request pacing when guest sessions are rate-limited.

YouTube controls are external to this program. HTTP 429, IP-based bot checks, private/deleted videos and login-gated content cannot be made universally downloadable by changing Python code. A 429 or bot-check failure is reported clearly and opens a per-run YouTube circuit breaker: remaining YouTube URLs in that batch are deferred without starting more yt-dlp sessions, while Instagram downloads can continue. Deferred URLs are checkpointed with status `deferred` and are selected automatically by the next normal run; unlike genuine extraction failures, they do not require `--retry-failed`.

An optional local proof-of-origin (PO) token provider can improve some yt-dlp YouTube requests without a Hugging Face token or YouTube account login. It is optional; the main pipeline does not require it.

Install its yt-dlp plugin into the active venv:

```powershell
pip install -e ".[youtube-pot]"
```

The plugin also needs its local provider service. One supported Node.js setup is:

```powershell
git clone --depth 1 --branch 2.0.2 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git "$env:USERPROFILE\bgutil-ytdlp-pot-provider"
cd "$env:USERPROFILE\bgutil-ytdlp-pot-provider\server"
npm ci
npx tsc
node build/main.js
```

Keep that server running on its default loopback address `127.0.0.1:4416` while the ShortsLM download run executes. Use a current Node.js 22+ installation. The provider is a third-party yt-dlp plugin; its maintainers explicitly state that a PO token does **not** guarantee bypassing 403 responses or bot checks, and it does not override IP-based login restrictions. Do not publish the provider port on a public network.

No Hugging Face token is read by local-only feature extraction. Public Faster-Whisper model weights may still be downloaded on first use if they are not already cached locally.

## Input files

Default input directory: **data/discovered_urls**

The runner reads both files below. Windows Explorer may hide the .txt extension, so the visible names can appear exactly as in the screenshot:

- instagram_reels.txt
- youtube_shorts.txt

It accepts the same names without the visible extension when the filesystem exposes them that way. Each line can contain one supported YouTube Shorts or Instagram Reel URL. Blank lines and lines starting with # are ignored. Duplicate platform IDs and unrecognized lines are counted and skipped.

The default scheduler interleaves Instagram and YouTube in stable round-robin order, so one input file does not consume the whole first batch.

## What is processed and where it is stored

For each selected video, the runner:

1. Downloads it into a unique temporary folder under .shortslm/local_feature_work_v4_1_4/downloads.
2. Runs the v4.1.3 feature engine (FFprobe, visual sampling/proxies, audio features, Faster-Whisper ASR, PaddleOCR text spans and QA, events, SFDL and optional Tier-A Parquet), then preserves downloader-supplied source metadata and creates an unlabeled VLM annotation template (local runner revision v4.1.4).
3. Deletes the local media download after feature extraction is complete.
4. Builds task-specific JSONL views for general-LM corpus curation, ASR segments, and VLM evidence, plus a training manifest. These are schema-ready views, not automatically approved training examples.
5. Publishes that video's artifacts together in one Git tree/commit update to the private repository: **Arhanpg/ShortsLM-Personal-Features**.
6. Marks the URL completed in SQLite only after the GitHub branch update succeeds.
7. Deletes the local feature directory after the confirmed upload.

Remote paths use:

**personal_pilot/features_v4_1_4/{youtube|instagram}/{media_id}.\***

The companion artifacts are:
- {media_id}.fe-v4.json
- {media_id}.sfdl.json
- {media_id}.tier-a.parquet (optional)
- {media_id}.vlm-annotation.json (unlabeled annotation template; not a training label)
- {media_id}.training-general-lm.jsonl (machine-evidence context; no generated target labels)
- {media_id}.training-asr.jsonl (timestamped ASR segments; audio asset and human transcript verification still required)
- {media_id}.training-vlm.jsonl (evidence references; frame/video assets and reviewed labels still required)
- {media_id}.training-manifest.json (schema, quality and eligibility gates)

No absolute laptop paths are retained in the uploaded feature JSON.

## Resume and deduplication

The persistent local ledger is:

**.shortslm/local_features_v4_1_4.sqlite3**

It is outside the repository's tracked files and is covered by .gitignore. It stores platform ID, canonical URL, state, attempts, media hash, upload commit, errors and publication state.

On startup the runner inspects the private feature repository and seeds the local ledger from existing feature JSON files across the previous output generations (features_v4, features_v4_1, features_v4_1_1, features_v4_1_2, and features_v4_1_4). That prevents already-published pilot videos from being selected again on a newly configured laptop. The local SQLite ledger is then the fast resume source for subsequent runs. When GitHub's recursive repository tree response is truncated, the runner falls back to checking candidate paths individually across the known v4 output prefixes.

Batch selection rules:

- **completed**: skipped by the normal command.
- **pending_publish**: retried automatically from retained local feature files; it is not downloaded or extracted again.
- **failed**: skipped by default so a persistent failing URL cannot block the next 1,000 unseen URLs. Use --retry-failed to include failed URLs in a later batch.
- **new/never-seen URLs**: selected in source-list order after platform interleaving, up to --limit.

Use the same command after each batch. The next call advances to the next unique uncompleted URLs. Do not delete .shortslm/local_features_v4_1_4.sqlite3 between runs. If you move to another laptop, the runner seeds completion from the private repository again.

## Parallelism and laptop GPU memory

Defaults:

- 4 bounded downloader threads.
- 2 concurrent complete-video feature jobs.
- 1 shared GPU inference slot for ASR/OCR when either stage is configured to use CUDA.
- 2 CPU threads per ASR CPU worker.
- GitHub publication is serialized and each clip is committed atomically.

The bounded producer/consumer queue prevents the whole 300k URL inventory or hundreds of MP4s being queued in RAM/disk at once. Downloads continue while the two feature workers process other clips.

ASR and OCR CUDA availability are detected independently. With --device auto --ocr-device auto, ASR uses CUDA when CTranslate2 reports a working CUDA device. When ASR uses CUDA, OCR defaults to CPU to avoid competing large model allocations on the RTX 3050's 4 GB VRAM. If you explicitly want OCR on CUDA instead, use --device cpu --ocr-device cuda. Runtime diagnostics print the actual selected devices; a working NVIDIA display driver alone is not treated as proof that either inference library can use CUDA.

The v4.1.3 feature engine retains the configured feature extraction path. This runner does not lower OCR sample count or disable ASR/audio analysis to improve throughput. It does not claim Pose, VLM, music mood or source separation outputs that are not configured in v4.1.3.

The `*.vlm-annotation.json` file is deliberately **UNLABELED**. It links hook-window, transcript, OCR, and visual-event evidence and defines targets for hook mechanisms, script/delivery, setup/escalation/payoff/CTA, visual storytelling, and engagement hypotheses. It does not assert a causal explanation for why a Reel received views. Baseline frame images are not exported, so this template is not yet VLM-training-ready. A later visual-asset-pack stage must retain selected frames in a suitable object store and add human-reviewed labels plus explicit model-training permission before fine-tuning.

## Training-readiness contract

The extraction run emits task-specific JSONL views per clip. They distinguish data-format readiness from permission and label readiness:

- General-LM view: transcript/OCR evidence is supplied as context; target text is null. Use it for curation and human-authored instruction examples, not as a fabricated answer.
- ASR view: one timestamped row per machine-generated speech segment, with language/script and quality flags. It is not fully ASR-trainable until the matching audio segment is retained/exported and the transcript is reviewed.
- VLM view: timestamped evidence references plus transcript/OCR context. It is not VLM-trainable until frame/video assets are exported, linked, and human annotations are added.
- Manifest: records modality counts, schema versions, rights status and explicit blocking reasons.

No automatic extractor can guarantee high-quality ground truth for every clip. ASR/OCR output can contain errors, proxy visual features are not semantic labels, and popularity metrics are not causal explanations. All generated rows remain `training_eligible: false` until a separate audited curation workflow supplies permission, required media assets, and human-reviewed targets. This prevents silently training on unlicensed media or treating model predictions as ground truth.

## GitHub HTTP 404 diagnosis

A fresh token alone does not prove that it can access a private repository. GitHub returns 404 when the authenticated account cannot see a private repository. The updated preflight performs a second `GET /user` identity check after a repository 404 and reports whether the token belongs to a different GitHub account or whether the authenticated account lacks repository visibility. It never prints the token and still stops before downloading videos.

For a fine-grained token:
1. Resource owner must be the account/organization that owns the destination repository.
2. Repository access must include the exact **ShortsLM-Personal-Features** repository.
3. Repository permissions must include **Metadata: Read** and **Contents: Read and write**.
4. If GitHub displays a pending organization approval state, an organization owner must approve it. Complete SSO authorization if required.
5. Verify the browser URL is exactly `https://github.com/Arhanpg/ShortsLM-Personal-Features` and the branch `main` exists.

If the repository URL itself returns 404 while signed into the expected account in a browser, the repository owner/name or account membership must be corrected before any CLI token can work.

## Windows installation

Open PowerShell in the repository root:

~~~~powershell
cd "D:\Shorts LLM\Shorts-Language-Model"

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
pip install -e ".[discovery,legacy-discovery,instagram-fallback,audio,ocr,fe-v4,dev]"
~~~~

Install FFmpeg and ffprobe and ensure both are on PATH. The existing discovery setup also recommends Deno 2.3+ or Node.js 22+ for yt-dlp's YouTube extraction runtime.

Use [GPU_SETUP_WINDOWS.md](GPU_SETUP_WINDOWS.md) for Windows CUDA 12/cuBLAS/cuDNN 9 and PaddlePaddle installation checks. Verify before the full batch:

~~~~powershell
nvidia-smi
shorts-lm doctor
python -c "import ctranslate2; print('CTranslate2 CUDA devices:', ctranslate2.get_cuda_device_count())"
python -c "import paddle; print('Paddle:', paddle.__version__, 'CUDA:', paddle.is_compiled_with_cuda(), 'device:', paddle.device.get_device())"
~~~~

The first real run should start with --limit 5 or --limit 10, even though the default requested batch is 1,000. This validates the actual Windows downloader, CUDA DLL setup, ASR/OCR runtime, GitHub token and cleanup behavior. After checking those outputs, use --limit 1000.

## Project-root .env configuration (recommended)

Create a file named `.env` directly in the repository root, next to `pyproject.toml`:

```text
Shorts-Language-Model/
  .env
  .env.example
  .gitignore
  pyproject.toml
  src/
```

Copy `.env.example` to `.env`, then set both token variables:

```dotenv
SHORTSLM_GITHUB_FINE_GRAINED_TOKEN=github_pat_your_fine_grained_token
SHORTSLM_GITHUB_CLASSIC_TOKEN=ghp_your_classic_token
```

Do not add quotes unless your token itself contains spaces (normal GitHub tokens do not). Do not put spaces around `=`. Keep the values private and never commit `.env`. The repository ignores `.env` and `.env.*`; only the empty `.env.example` template is tracked.

The runner loads `.env` from the current project working directory using python-dotenv. Existing process environment variables take precedence over values in the file. When no explicit token option is passed, it tries credentials in this order:

1. `SHORTSLM_GITHUB_FINE_GRAINED_TOKEN`
2. `SHORTSLM_GITHUB_CLASSIC_TOKEN`
3. Legacy `GH_TOKEN`
4. Legacy `GITHUB_TOKEN`

It validates each token against the actual private repository and the configured branch before selecting it. The first credential that can read the repository and branch is selected; the output identifies the credential source but never displays the token. If the fine-grained token cannot see the repo, the classic token is tried automatically. If neither works, the error reports the reason for each attempt. If both environment variables contain the same token, it is tried only once.

The explicit `--github-token`, `--github-token-prompt`, and `--github-token-gh-cli` modes remain exclusive overrides; they do not silently fall back to .env. Remove these options to use automatic dual-token selection.

## GitHub token and destination preflight

The destination is the private repository **Arhanpg/ShortsLM-Personal-Features**. Create a fine-grained personal access token restricted to that repository with:

- **Contents: Read and write**
- **Metadata: Read** (GitHub's required repository metadata permission)

For a token owned by an organization, complete any required organization approval or SSO authorization. A private-repository HTTP 404 usually means the token cannot see that repository; it is not proof the repository does not exist.

The CLI accepts a token in either of these ways:

1. `--github-token "YOUR_TOKEN"` — direct command-line value, as requested. **PowerShell may save this exact command (including the token) in command history, and process arguments may be visible to local processes.** Use a trusted personal computer and clear your PowerShell history afterward.
2. `--github-token-prompt` — recommended safer alternative. The CLI prompts for the token with input hidden, so it is not placed in the command or PowerShell history.
3. `--github-token-gh-cli` — asks the installed GitHub CLI for the currently authenticated `github.com` token using `gh auth token`. This avoids copying the token into PowerShell variables or command arguments. First verify the desired account with `gh auth status`.

A token passed through `--github-token` takes precedence over an old `GH_TOKEN` environment value. With `--github-token-prompt`, the runner always asks for a fresh hidden value and deliberately ignores `GH_TOKEN`; this avoids accidentally reusing a stale or under-scoped environment token. The two options cannot be used together. The token is not printed by the program or written into any artifact.

Because the GitHub CLI connection and the `GH_TOKEN` environment variable can differ, the recommended first check on a machine already signed in with GitHub CLI is:

~~~~powershell
shorts-lm features check-destination --github-token-gh-cli --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main
~~~~

The `--github-token-prompt` option always asks for a fresh token and ignores any existing `GH_TOKEN`, preventing stale environment values from taking precedence.

Before downloading any videos, verify access:

~~~~powershell
shorts-lm features check-destination --github-token-prompt --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main
~~~~

Or, with a token supplied inline:

~~~~powershell
shorts-lm features check-destination --github-token "YOUR_TOKEN" --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main
~~~~

The preflight checks that GitHub can see the repository, confirms it is private, and verifies the requested branch. It does not download media.

## Commands

First run a five-video smoke test with the hidden token prompt:

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 5 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_4" --asr-model large-v3-turbo --device auto --ocr-device auto --github-token-prompt
~~~~

The direct inline-token form is also supported (replace the placeholder with your token; note the shell-history/process-argument risk):

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 5 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_4" --asr-model large-v3-turbo --device auto --ocr-device auto --github-token "YOUR_TOKEN"
~~~~

After verifying the five-video output, run the requested 1,000-video batch:

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 1000 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_4" --asr-model large-v3-turbo --device auto --ocr-device auto --github-token-prompt
~~~~

Use `--github-token "YOUR_TOKEN"` instead of `--github-token-prompt` to pass the token inline. Repeat the 1,000-video command to advance to the next unique, uncompleted videos.

If GitHub returns 404, the command now explains that private repositories are hidden from tokens without access and lists the token permissions to verify. The runner stops before media download.

Check progress:

~~~~powershell
shorts-lm features status
~~~~

The local completion database is `.shortslm/local_features_v4_1_4.sqlite3`. It is intentionally separate from the previous v4.1.3 run state. Remote feature IDs from all previous v4 prefixes are checked when seeding deduplication.


## What remains on the laptop

Persistent (small) files:

- .shortslm/local_features_v4_1_4.sqlite3 — completed/pending job state and resume ledger.
- .shortslm/fe_v4_stage_ledger.sqlite3 — per-modality stage cache/checkpoints.
- .shortslm/local-feature-failures.jsonl — failed URL and error summaries.
- .shortslm/reports/ — local run summaries.

For each successfully uploaded video, its MP4 temporary directory and complete per-video feature output directory (including JSON, SFDL, Parquet, VLM annotation, and per-stage cache artifacts) are removed. Feature-directory deletion retries transient Windows file-lock errors. The SQLite completion ledger retains the local-output path until deletion is verified; if the laptop loses power or Windows temporarily prevents deletion after the GitHub commit, the next run retries cleanup before processing new URLs. If an upload fails, the MP4 is removed but the feature directory is intentionally retained as a retry queue; it is deleted immediately after a later successful publication. The small SQLite job ledger and run/failure logs remain locally; they do not contain the extracted feature files.

The runner never deletes or modifies the original source URL text files.

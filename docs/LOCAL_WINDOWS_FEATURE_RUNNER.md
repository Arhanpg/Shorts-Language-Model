# Local-only laptop mode (v4.2.4)

The runner now supports a local-only mode. It downloads and analyzes permitted YouTube Shorts/Instagram Reels on the Windows computer, does not resolve or validate a GitHub token, never contacts the GitHub API, and never publishes artifacts. Video-platform access is still required to acquire media.

Default durable output root:

`F:\Personal features\ShortsLM-Personal-Features\personal_pilot\Local features`

Each processed item is stored under `<output-root>\\<youtube|instagram>\\<media-id>\\`. The folder contains the sanitized feature JSON, SFDL JSON, optional Tier-A Parquet, VLM annotation template, task-specific training JSONL views, training manifest, and `local-run-manifest.json`.

Permanent deduplication state lives in the ShortsLM checkout at `<ShortsLM repo>\\.shortslm\\local_features.sqlite3`, not on the feature-output drive. The first run migrates the previous `<output-root>\\.shortslm\\local_features_v4_1_4.sqlite3` database when it exists. If that old SQLite file is already missing, the runner performs a one-time recovery scan of valid per-video `local-run-manifest.json` files on F: and seeds their completed IDs. **Run once before deleting the old F: `.shortslm` folder or retained feature folders.** After the scan/migration, the project-local database survives deletion/replacement of URL text files and deletion of F: feature folders.

Temporary MP4 downloads and scratch files remain under `<output-root>\\.work\\downloads\\`. The project-local `.shortslm` folder holds the SQLite job ledger, modality stage ledger, failure log, and run reports. Do not delete `<ShortsLM repo>\\.shortslm\\local_features.sqlite3` during routine cleanup.

Normal pilot command:

```powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 25 --platform all --download-workers 3 --feature-workers 2 --asr-model large-v3-turbo --device auto --cpu-threads 6 --ocr-device auto --local-only
```

For a quality-preserving run that requires Whisper CUDA, use `--device cuda`; an ASR CUDA initialization or inference failure is reported instead of silently falling back to CPU. `--device auto` selects CUDA when its runtime checks pass and can still use CPU when CUDA is unavailable. On the 4 GB RTX 3050, OCR defaults to CPU while Whisper uses the GPU; video decoding, visual probes, and librosa audio features also have CPU stages. Those CPU stages are expected and do not indicate that Whisper used CPU.

Repeat the same command with `--limit 1000` to process the next unseen batch. Completed IDs are always skipped; duplicate query parameters or alternate URL forms for the same platform ID normalize to one unique job. Atomic SQLite claims protect against two simultaneous runs selecting the same IDs. Active jobs have renewable leases; unfinished claims are released as `deferred` when a run exits.

The legacy `--reprocess-completed` flag is ignored. It cannot bypass deduplication. For a deliberate one-time refresh of already completed feature bundles, use the separate local-only recovery command below. It selects only completed IDs and never adds unseen URLs:

```powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 25 --platform all --download-workers 3 --feature-workers 2 --asr-model large-v3-turbo --device cuda --cpu-threads 6 --ocr-device auto --local-only --rebuild-completed
```

Existing bundles are backed up before rebuilding and restored, with the completed state retained, if a rebuild fails or is interrupted. Do not include `--rebuild-completed` in normal batches. Use `--retry-failed` only to retry permanent failures; deferred YouTube IDs are eligible on the next normal run.
Use this rebuild mode for completed outputs produced during the CUDA-to-CPU fallback incident; the ASR stage revision has changed so old cached CPU transcripts will be regenerated.

## v4.2.4 OCR routing, sampling, and per-item quality gates

The v4.2.4 OCR path runs the recognizer for the ASR spoken-language hint together with a separate English-caption fallback by default. This helps when speech and on-screen captions use different languages. It does not claim to detect the visual script before recognition: script counts are computed only from Unicode characters returned by OCR, and do not establish that unseen or unsupported text is absent. Additional language routes can be configured explicitly; unsupported routes remain warnings rather than being substituted with unrelated recognizers.

OCR timestamps are sampled within the existing `--ocr-max-frames` budget, preserving opening/hook and tail coverage while incorporating a spread of detected shot-cut timestamps. The frame budget is not increased automatically, so laptop inference cost stays bounded.

Every feature bundle records ASR/OCR execution status, speech-presence status, OCR recognizer routes, recognized scripts, sampled timestamps, and modality-specific QA flags. Zero ASR segments when an audio stream exists is `UNVERIFIED_ZERO_SEGMENTS`; it is not proof of silence. Zero OCR detections are scoped to the sampled frames and recognizers that actually ran; they are not proof that the clip contains no visible text. Failed or skipped ASR/OCR stages require review. `AUTOMATED_CHECKS_PASSED_NOT_ACCURACY_CERTIFIED` means only that structural checks raised no current flags; WER/CER and actual semantic quality still require a human-reviewed benchmark.

Check progress with `shorts-lm features status`.

**Rights and training:** public accessibility does not grant permission to download, retain, redistribute, or use media for model training. The runner records rights as not assessed unless supported metadata says otherwise. Training views remain ineligible until permission and human-review gates are satisfied. Follow applicable platform terms, creator permissions, and local law.

---

# Local Windows ShortsLM Feature Extraction (v4.2.4)

This is the native Windows CLI runner for the discovered YouTube Shorts and Instagram Reels URL lists. It does not use Google Colab.

## v4.2.3 quality and throughput improvements

### OCR throughput and language coverage

The previous laptop run spent 136–744 seconds per clip in OCR. The revised path uses one cached PP-OCRv6 small detector with script-specific PP-OCRv5 mobile recognizers, ONNX Runtime CPU inference, a 4–6-thread intra-op budget, sequential execution, and recognition batching. The graph optimization level is the numeric ONNX Runtime enum value `99` (`ORT_ENABLE_ALL`); the prior string value caused the 25 inspected v4.2.0 bundles to fail OCR initialization entirely.

Recognizer selection is driven by Whisper's detected spoken language, which is only a hint for the on-screen script:

- English uses the English-specific `en_PP-OCRv5_mobile_rec`.
- Supported Latin-script languages use `latin_PP-OCRv5_mobile_rec`.
- Simplified/Traditional Chinese and Japanese use the PP-OCRv5 multilingual `PP-OCRv5_mobile_rec`.
- Korean uses `korean_PP-OCRv5_mobile_rec`.
- Hindi, Marathi and other documented Devanagari languages use `devanagari_PP-OCRv5_mobile_rec`.
- Tamil, Telugu, Arabic/Urdu/Sindhi, Thai, Greek and Cyrillic use their documented PP-OCRv5 recognizers.
- Kannada uses the documented `ka_PP-OCRv3_mobile_rec` checkpoint. All OCR spans, regardless of language, still require manual review.

The ASR language does not prove the captions or overlays use that same script. The OCR modality is marked partial when selected from a speech-language hint; review OCR text before using it as a label. When there is no verified local recognizer for a script, OCR is marked `unavailable` and is not run with an unrelated recognizer. The current local PaddleOCR setup does not yet cover every Indian script, including Bengali, Gujarati, Malayalam, Odia and Punjabi. These languages need a separately validated scene-text model before OCR-dependent training; no English fallback is used.

The 12-frame evidence cap is retained. The recognizer cache is process-wide and bounded, so repeated languages reuse loaded models instead of initializing them for every video. The model names follow [PaddleOCR's current text-recognition model table](https://www.paddleocr.ai/latest/en/version3.x/module_usage/text_recognition.html).

### ASR and Windows process safety

The Faster-Whisper CPU fallback now defaults to **6 CPU threads** (previously 2), while retaining `large-v3-turbo`, INT8 CPU inference, beam size 3, and segment-level timestamps. This increases CPU parallelism when CUDA is unavailable; the real throughput gain depends on the laptop's CPU and must be checked from the next run report. Override it with `--cpu-threads N` when benchmarking. It does not change OCR model selection or lower the ASR model size.

For GPU ASR, `--device auto` needs the CUDA 12 cuBLAS and cuDNN 9 runtime libraries used by current CTranslate2/Faster-Whisper. If either is missing, the runner intentionally falls back to CPU. The 4 GB GPU policy keeps OCR on CPU when ASR acquires CUDA, avoiding two large inference stacks competing for VRAM. Confirm the actual `asr.engine` and device in the report; do not infer GPU use from `nvidia-smi` alone.

The persistent child worker now uses Faster-Whisper directly and does **not** import VidTrace or PaddlePaddle. The previous VidTrace shutdown path called a GPU cleanup routine that imported Paddle into the ASR child process while the parent process already held PaddleOCR, matching the `libpaddle.pyd` conflict in the Windows log. ASR remains one warm, serialized worker with timeout/restart protection; startup now checks for the CUDA 12 cuBLAS and cuDNN 9 runtime libraries as well as the CTranslate2 device count. If a required DLL is missing, the run selects CPU deliberately and reports the missing library, rather than starting CUDA and paying for a failed initialization on each batch. GPU inference concurrency remains one to protect the 4 GB RTX 3050.

### Parallelism

Use two whole-video feature jobs. This overlaps downloading, video decoding, visual analysis and audio analysis for different clips while the shared OCR predictor and the single GPU ASR worker retain safe serialized ownership. Keep download workers at three or four; YouTube extractor sessions remain serialized, while Instagram downloads can overlap. Do not raise feature workers above two on the 4 GB GPU laptop until a measured run shows adequate VRAM headroom.

### YouTube download latency

The previous runner introduced a random 5–10 second pause before each YouTube video download. That delay is removed. ShortsLM now uses a 0.5 second gap between YouTube extractor requests, caps downloads at 1080p for short-form feature analysis, and uses Deno when it is installed. It no longer forces an arbitrary Node executable into yt-dlp's JavaScript challenge solver. Current yt-dlp guidance recommends Deno 2.3+; Node requires version 22+ and should be explicitly selected only when compatible. See the [yt-dlp EJS runtime guide](https://github.com/yt-dlp/yt-dlp/wiki/EJS).

Install Deno on Windows (PowerShell):

```powershell
irm https://deno.land/install.ps1 | iex
```

Open a new PowerShell window and verify:

```powershell
deno --version
```

The updated `yt-dlp[default]` dependency includes the EJS support package. The downloader still serializes YouTube requests and uses a run-level circuit breaker after a 429 or bot check. No downloader can guarantee anonymous access to every YouTube URL.

### Upgrade and first batch

Update the installed inference packages after merging the PR:

```powershell
python -m pip install --upgrade "paddleocr>=3.7,<4" "onnxruntime>=1.20,<2" "yt-dlp[default]>=2026.11.23"
```

Do not use `--reprocess-completed`: this flag is deprecated and ignored. The project-local ledger migrates completed IDs from the legacy F: database when present; those IDs remain excluded even if their feature folders or source URL files are deleted. Use `--rebuild-completed` only for a deliberate local-only repair of completed bundles; it rebuilds only completed IDs and never selects new URLs. Use `--retry-failed` only when you intend to retry prior permanent failures. Deferred YouTube IDs are selected automatically by the next normal run.

## Input files

Default input directory: **data/discovered_urls**

The runner reads both files below. Windows Explorer may hide the .txt extension, so the visible names can appear exactly as in the screenshot:

- instagram_reels.txt
- youtube_shorts.txt

It accepts the same names without the visible extension when the filesystem exposes them that way. Each line can contain one supported YouTube Shorts or Instagram Reel URL. Blank lines and lines starting with # are ignored. Duplicate platform IDs and unrecognized lines are counted and skipped.

The default scheduler interleaves Instagram and YouTube in stable round-robin order, so one input file does not consume the whole first batch.

## What is processed and where it is stored

For each selected video, the runner:

1. Downloads it into a unique temporary folder under `<output-root>/.work/downloads` in local-only mode.
2. Runs the v4.2.3 feature engine (FFprobe, full-duration visual sampling/proxies, audio features, Faster-Whisper ASR, cached PP-OCRv6 small text spans and QA, events, SFDL and optional Tier-A Parquet), then preserves downloader-supplied source metadata and creates an unlabeled VLM annotation template.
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

**`<ShortsLM repo>/.shortslm/local_features.sqlite3`**

This database is in the project checkout and is covered by `.gitignore`. It stores platform ID, canonical URL, state, attempts, media hash, upload commit, errors, completion timestamps and active claim leases. The first run imports old completed IDs from the legacy output-root database when present; subsequent runs use only the project-local ledger. It is not removed when URL text files or F: feature folders are deleted.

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

ASR and OCR CUDA availability are detected independently. For Faster-Whisper, `--device auto` checks the CTranslate2 device count and the runtime libraries required by the installed CTranslate2 build before selecting CUDA. On Windows, the current Faster-Whisper GPU requirements include CUDA 12 cuBLAS and cuDNN 9. Your uploaded terminal log showed `cublas64_12.dll` missing; the old detector reported a CUDA device but did not verify these DLLs, so the worker retried CUDA and fell back to CPU. The updated startup probe selects CPU deliberately and reports the missing library instead of repeating failed GPU initialization. With a usable ASR CUDA runtime, OCR defaults to CPU on the shared RTX 3050 4 GB GPU. The OCR ONNX setting is corrected to numeric value `99` (`ORT_ENABLE_ALL`) rather than the string that caused all OCR stages in your v4.2.0 pilot to fail.

The v4.2.3 feature engine retains the 12-frame OCR evidence limit, ASR, audio analysis and full-duration visual sampling. It changes the CPU OCR model/runtime profile and safe process ownership; it does not claim Pose, VLM, music mood or source separation outputs that are not configured.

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
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 5 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_4" --asr-model large-v3-turbo --device auto --cpu-threads 6 --ocr-device auto --github-token-prompt
~~~~

The direct inline-token form is also supported (replace the placeholder with your token; note the shell-history/process-argument risk):

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 5 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_4" --asr-model large-v3-turbo --device auto --cpu-threads 6 --ocr-device auto --github-token "YOUR_TOKEN"
~~~~

After verifying the five-video output, run the requested 1,000-video batch:

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 1000 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_4" --asr-model large-v3-turbo --device auto --cpu-threads 6 --ocr-device auto --github-token-prompt
~~~~

Use `--github-token "YOUR_TOKEN"` instead of `--github-token-prompt` to pass the token inline. Repeat the 1,000-video command to advance to the next unique, uncompleted videos.

If GitHub returns 404, the command now explains that private repositories are hidden from tokens without access and lists the token permissions to verify. The runner stops before media download.

Check progress:

~~~~powershell
shorts-lm features status
~~~~

The local completion database is `<ShortsLM repo>/.shortslm/local_features.sqlite3`. It is intentionally separate from the previous v4.1.3 run state. Remote feature IDs from all previous v4 prefixes are checked when seeding deduplication.


## What remains on the laptop

Persistent (small) project-state files in the ShortsLM checkout:

- `.shortslm/local_features.sqlite3` — completed/pending job state, immutable ID history, and active leases.
- `.shortslm/fe_v4_stage_ledger.sqlite3` — per-modality stage cache/checkpoints.
- `.shortslm/local-feature-failures.jsonl` — failed URL and error summaries.
- `.shortslm/reports/` — local run summaries.

Temporary media downloads and scratch files are under the F: output root's `.work/downloads/`. Completed per-video feature folders remain under the F: output root in local-only mode. Do not delete the project-local SQLite file during routine disk cleanup.

For each successfully uploaded video, its MP4 temporary directory and complete per-video feature output directory (including JSON, SFDL, Parquet, VLM annotation, and per-stage cache artifacts) are removed. Feature-directory deletion retries transient Windows file-lock errors. The SQLite completion ledger retains the local-output path until deletion is verified; if the laptop loses power or Windows temporarily prevents deletion after the GitHub commit, the next run retries cleanup before processing new URLs. If an upload fails, the MP4 is removed but the feature directory is intentionally retained as a retry queue; it is deleted immediately after a later successful publication. The small SQLite job ledger and run/failure logs remain locally; they do not contain the extracted feature files.

The runner never deletes or modifies the original source URL text files.

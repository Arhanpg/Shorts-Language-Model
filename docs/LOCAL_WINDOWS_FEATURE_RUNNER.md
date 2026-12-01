# Local Windows ShortsLM Feature Extraction (v4.1.3)

This is the native Windows CLI runner for the discovered YouTube Shorts and Instagram Reels URL lists. It does not use Google Colab.

## Input files

Default input directory: **data/discovered_urls**

The runner reads both files below. Windows Explorer may hide the .txt extension, so the visible names can appear exactly as in the screenshot:

- instagram_reels.txt
- youtube_shorts.txt

It accepts the same names without the visible extension when the filesystem exposes them that way. Each line can contain one supported YouTube Shorts or Instagram Reel URL. Blank lines and lines starting with # are ignored. Duplicate platform IDs and unrecognized lines are counted and skipped.

The default scheduler interleaves Instagram and YouTube in stable round-robin order, so one input file does not consume the whole first batch.

## What is processed and where it is stored

For each selected video, the runner:

1. Downloads it into a unique temporary folder under .shortslm/local_feature_work/downloads.
2. Runs the v4.1.3 feature engine (FFprobe, visual sampling/proxies, audio features, Faster-Whisper ASR, PaddleOCR text spans and QA, events, SFDL and optional Tier-A Parquet).
3. Deletes the local media download after feature extraction is complete.
4. Publishes that video's artifacts together in one Git tree/commit update to the private repository: **Arhanpg/ShortsLM-Personal-Features**.
5. Marks the URL completed in SQLite only after the GitHub branch update succeeds.
6. Deletes the local feature directory after the confirmed upload.

Remote paths use:

**personal_pilot/features_v4_1_3/{youtube|instagram}/{media_id}.\***

The companion artifacts are:
- {media_id}.fe-v4.json
- {media_id}.sfdl.json
- {media_id}.tier-a.parquet (optional)

No absolute laptop paths are retained in the uploaded feature JSON.

## Resume and deduplication

The persistent local ledger is:

**.shortslm/local_features_v4_1_3.sqlite3**

It is outside the repository's tracked files and is covered by .gitignore. It stores platform ID, canonical URL, state, attempts, media hash, upload commit, errors and publication state.

On startup the runner inspects the private feature repository and seeds the local ledger from existing feature JSON files across the previous output generations (features_v4, features_v4_1, features_v4_1_1, features_v4_1_2, and features_v4_1_3). That prevents already-published pilot videos from being selected again on a newly configured laptop. The local SQLite ledger is then the fast resume source for subsequent runs. When GitHub's recursive repository tree response is truncated, the runner falls back to checking candidate paths individually across the known v4 output prefixes.

Batch selection rules:

- **completed**: skipped by the normal command.
- **pending_publish**: retried automatically from retained local feature files; it is not downloaded or extracted again.
- **failed**: skipped by default so a persistent failing URL cannot block the next 1,000 unseen URLs. Use --retry-failed to include failed URLs in a later batch.
- **new/never-seen URLs**: selected in source-list order after platform interleaving, up to --limit.

Use the same command after each batch. The next call advances to the next unique uncompleted URLs. Do not delete .shortslm/local_features_v4_1_3.sqlite3 between runs. If you move to another laptop, the runner seeds completion from the private repository again.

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

## GitHub token

Create a fine-grained token restricted to **Arhanpg/ShortsLM-Personal-Features** with repository **Contents: Read and write** permission. The token is read from the GH_TOKEN environment variable. It is never saved in the repository, printed by the CLI or included in command arguments.

In PowerShell, enter it using the hidden prompt:

~~~~powershell
$secureToken = Read-Host "GitHub fine-grained token" -AsSecureString
$tokenPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
try {
    $env:GH_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($tokenPointer)
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($tokenPointer)
}
~~~~

The runner refuses to publish if the destination repository is not private or the token cannot access the repository/branch.

## Commands

Check the next 1,000 unique URLs without downloading. When GH_TOKEN is set, this also seeds completion from the private feature repository; without GH_TOKEN it can only use the local SQLite ledger, so the displayed preview may include videos already present remotely:

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 1000 --platform all --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_3" --dry-run
~~~~

Process the first 5 videos as a Windows/GPU smoke test:

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 5 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_3" --asr-model large-v3-turbo --device auto --ocr-device auto
~~~~

After checking the five outputs and runtime device lines, run the requested 1,000:

~~~~powershell
shorts-lm features run --input-dir "D:\Shorts LLM\Shorts-Language-Model\data\discovered_urls" --limit 1000 --platform all --download-workers 4 --feature-workers 2 --destination-repo "Arhanpg/ShortsLM-Personal-Features" --destination-branch main --destination-prefix "personal_pilot/features_v4_1_3" --asr-model large-v3-turbo --device auto --ocr-device auto
~~~~

Run that same 1,000-video command again for the next batch. Completed IDs are skipped automatically. If some URLs failed and you want to retry them later, add --retry-failed.

Check progress:

~~~~powershell
shorts-lm features status
~~~~

Clear the GitHub token when finished:

~~~~powershell
Remove-Item Env:\GH_TOKEN
~~~~

## What remains on the laptop

Persistent (small) files:

- .shortslm/local_features_v4_1_3.sqlite3 — completed/pending job state and resume ledger.
- .shortslm/fe_v4_stage_ledger.sqlite3 — per-modality stage cache/checkpoints.
- .shortslm/local-feature-failures.jsonl — failed URL and error summaries.
- .shortslm/reports/ — local run summaries.

For each successfully uploaded video, its MP4 temporary directory and feature output directory are removed. When an upload fails after extraction, the MP4 is still removed and the feature directory stays locally as a retry queue. At the beginning of the next run, pending uploads are retried before selecting new URLs. The local feature directory is removed after the remote publication succeeds. A completed job temporarily retains its local-output path in SQLite until cleanup is verified; if the laptop loses power between the GitHub commit and local deletion, the next run removes that completed directory before processing new URLs.

The runner never deletes or modifies the original source URL text files.

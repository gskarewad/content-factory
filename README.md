
# Marathi Content Pipeline

A local Python pipeline that turns a YouTube video into a Marathi-narrated video.

## 1. What it does

1. Downloads YouTube audio.
2. Transcribes speech into timestamped text.
3. Translates and refines the text in Marathi.
4. Generates Marathi narration using Gemini TTS.
5. Creates landscape and portrait story images.
6. Generates a Marathi title and saves it as metadata.
7. Renders and verifies a 480p landscape video and two 30-second opening portrait Shorts.

## 2. Requirements

- Linux or macOS (or Docker)
- Python 3.10 (for local setup)
- FFmpeg and FFprobe (installed on system `PATH` or placed in `bin/`)
- Internet access
- Google Gemini API key

## 3. Setup on a new machine

### Option A: Local setup

```bash
git clone <YOUR_GITHUB_REPO_URL>
cd marathi-content-pipeline

# Install system FFmpeg (Ubuntu/Debian)
sudo apt-get update && sudo apt-get install -y ffmpeg

# Create venv, install locked dependencies, initialize DB, and create .env
./setup.sh
```

Edit `.env` and set your `GEMINI_API_KEY`. Optionally set `GEMINI_KEY_IMAGE` to use a separate key for the image stage only (title, visual prompt and images); it falls back to `GEMINI_API_KEY` when unset.

### Option B: Docker setup

```bash
git clone <YOUR_GITHUB_REPO_URL>
cd marathi-content-pipeline
cp .env.example .env
# Edit .env and set GEMINI_API_KEY
docker compose build
```

## 4. Project layout

| Path | Purpose |
|---|---|
| `setup.sh` | Fresh-machine bootstrap script (`venv/`, dependencies, DB, directories) |
| `venv/`, `bin/` | Local Python environment and optional local FFmpeg binaries |
| `config/settings.json` | Model, transcription, rendering, and YouTube settings |
| `config/requirements-lock.txt` | Pinned Python dependencies |
| `.env` | API credentials (copied from `.env.example`; keep private) |
| `secrets/` | YouTube OAuth client secret and token (local only; see `secrets/README.md`) |
| `scripts/` | Scripts for each stage |
| `input/audio/` | Downloaded source audio |
| `models/` | Cached `faster-whisper` models (downloaded automatically on first run) |
| `data/transcripts/` | Transcript text and JSON |
| `data/translations/` | Marathi and refined scripts |
| `data/audio/` | Generated narration |
| `data/images/` | Images, visual prompt, title metadata |
| `data/video/` | Rendered videos |
| `data/jobs/`, `logs/` | Job reports, logs, and PID files |

Do not commit `.env`, `venv/`, `secrets/` credentials, `bin/`, `models/`, or generated media in `data/` to source control.

## 5. Run the pipeline

```
bash
source /home/palak/marathi-content-pipeline/venv/bin/activate
```

```bash
./run_pipeline.sh "https://www.youtube.com/watch?v=VIDEO_ID"
```

Or with Docker:

```bash
docker compose run --rm pipeline python scripts/run_pipeline.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

The local launcher runs in the background and prints the PID, log path, and monitoring command.

Monitor progress:

```bash
tail -f logs/PIPELINE_LOG.log
```

To upload videos to youtube channel:

```bash
./venv/bin/python scripts/upload_youtube.py --video-id VIDEO_ID
```

Use the actual log filename printed by the launcher.

### Test a short audio section

Run only transcription, translation, refinement, and narration for the first
three minutes (180 seconds):

```bash
./venv/bin/python scripts/test_audio_sample.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

Or use an already-downloaded audio file, select another section, and optionally
override the narrator voice:

```bash
./venv/bin/python scripts/test_audio_sample.py input/audio/FILE.wav --start 60 --seconds 120 --voice Charon
```

`--start` and `--seconds` are in seconds. Each run prints a new directory under
`data/audio-tests/` containing the source clip, scripts, progress, and
`marathi-kore-full.wav`. It does not generate images or video or overwrite
full-pipeline outputs. The existing speech speed and shared TTS quota apply.
If quota prevents completion, the script prints a command to resume TTS in the
same directory. URL inputs use the normal downloader, which may download the
whole source audio before extracting the selected section; a local file avoids
another download.

`source.wav` is the original-language clip, not the generated narration. If
voice analysis fails, use the printed retry command and add `--voice Kore` or
`--voice Charon` to skip automatic voice selection. This reuses the sample's
existing Marathi script.

## 6. Stage flow and handover

`scripts/run_pipeline.py` controls the order, records stage status, and skips completed outputs when resuming.

Each stage consumes the previous stage's output.
Translation and refinement use conversational Marathi with familiar English
words where they sound natural, while preserving the story.

| Stage | Input | Output passed forward |
|---|---|---|
| Download | YouTube URL | Audio in `input/audio/` |
| Transcription | Audio | Timestamped `.txt` and `.json` in `data/transcripts/` |
| Translation | Transcript | Marathi script in `data/translations/` |
| Refinement | Marathi script | Refined Marathi script |
| TTS | Refined script + original audio | `marathi-kore-full.wav` in `data/audio/VIDEO_ID/` |
| Images/title | Refined script | `landscape.png`, `portrait.png`, `story_metadata.json` |
| Rendering | WAV + images | 480p landscape MP4 and 480x854 portrait Shorts in `data/video/` |
| Verification | MP4 + narration / manifest | Codec, resolution, duration checks and job report |

The Marathi title is saved in `story_metadata.json` and the job report. It is not overlaid on the image or video.
On upload, the pipeline translates it into English and uses `Marathi title | English title`, balancing both within
YouTube's 100-character limit and reserving room for any part label. The English translation is cached in
`story_metadata.json` for future uploads. Existing YouTube uploads are not modified.

## 7. Configuration

Edit `config/settings.json` to change model names, transcription settings, quality, or output formats.

The online pipeline assigns model sets `0`, `1`, and `2` in rotation to new
video jobs. All three initially contain the same models; edit each set as
needed. A resumed job retains its original model names even if settings change.
Older jobs without a saved set use set `0`; their existing TTS progress must
match it. Model selection happens after a successful download. The translation
stage can still use its existing fallback when the selected model is unavailable.

`config/model-rotation.json` stores the next set for a new job. Commit this file
and push/pull it to synchronize the counter between devices; Git does not
synchronize it automatically, and concurrent runs on separate devices can
select the same set. Job snapshots live in local `data/jobs/` and are not
synchronized by Git. Offline runs and standalone scripts use set `0` and do
not advance the counter.

For Gemini image generation, set `images.gemini_model`. The `--image-model` option
overrides it when running `scripts/generate_story_images.py` directly. The
separate `images.model` setting is for the local image backend. Existing images
are reused on resume; changing the model does not regenerate them.

Transcription uses faster-whisper `small` on CPU with `int8`. It can take time; sustained high CPU usage means it is working.

The workflow runs unattended, without script or audio approval pauses.

For new TTS runs, the pipeline sends three short samples of the original audio
to the configured refinement model to estimate the primary narrator's audible
voice presentation. It uses `Kore` for feminine or uncertain results and
`Charon` for masculine results; this is not a determination of gender identity.
It also sends the refined script to that model to plan context-aware delivery.
The TTS model and configured speech speed are unchanged. TTS requests retain the
existing 7,000-character limit; this is not a 5,000–6,000-token guarantee.
Voice analysis and delivery planning make additional refinement-model API
requests and may incur separate usage or quota charges.

To skip original-audio analysis, optionally add a `tts` object in
`config/settings.json` with `"voice_override": "Kore"` (or another supported
voice). `feminine_voice` and `masculine_voice` in the same object override the
automatic choices. When calling `scripts/generate_tts.py` directly, pass
`--source-audio PATH` for automatic selection or `--voice VOICE` for an
override. Without either, the default voice is used with a warning.

## 8. Resume and troubleshooting

- If interrupted, run the same URL again. Completed stages should be skipped when outputs exist.
- Check the run's log in `logs/` before restarting.
- Refinement retries Gemini 503 high-demand errors with backoff. If they persist,
  rerun the same URL later; completed refinement batches are retained.
- TTS saves chunk progress, so completed chunks can be reused.
- The TTS stage retries Gemini 503 errors up to three times, waiting 10, 20,
  then 40 seconds. Audio generation retries count toward the daily request
  limit; if it is reached, resume when quota is available.
- TTS progress from before context-aware narration cannot be safely resumed.
  Keep the old audio folder and use a separate video ID/output folder for a new
  run. Progress also rejects changed scripts, source audio, models, or voices.
- Translation and refinement progress created before the conversational
  Marathi-English update cannot be resumed safely. Rename the corresponding
  `.progress.json` or `.refine-progress.json` file before restarting that
  stage. Existing completed outputs remain unchanged and are reused on resume.
- If TTS stops due to quota, resume when quota is available.
- Keep a video's `data/` files to reuse completed work.
- For Gemini authentication errors, check `.env` locally. Never share the API key.

## 9. Main scripts

- `run_pipeline.sh` — background launcher
- `scripts/run_pipeline.py` — orchestration and resume logic
- `scripts/transcribe.py` — speech-to-text
- `scripts/translate.py` — Marathi translation
- `scripts/refine_marathi.py` — script refinement
- `scripts/generate_tts.py` — Marathi speech generation
- `scripts/generate_story_images.py` — images, visual prompt, and title
- `scripts/render_landscape.py` — landscape rendering
- `scripts/render_portrait.py` — opening Shorts or full-story portrait parts
- `scripts/verify_video.py` — output verification
- `scripts/youtube_auth.py` — YouTube OAuth authorization and channel verification
- `scripts/upload_youtube.py` — upload landscape and portrait videos to YouTube

## 10. Portrait parts (single command)

To generate vertical (`480x854`) videos for an already-processed video:

```bash
# Local
./venv/bin/python scripts/render_portrait.py --video-id VIDEO_ID

# Docker
docker compose run --rm pipeline python scripts/render_portrait.py --video-id VIDEO_ID
```

By default, `output.portrait_mode` is `"opening"` in `config/settings.json`: `short-1.mp4` covers seconds 0–30 and `short-2.mp4` covers seconds 30–60. If the narration ends sooner, the last Short is shorter and no empty Short is created. Set the mode to `"full"` to restore the previous 2–3 minute numbered parts and natural-pause splitting. Both online and offline flows use this setting. Outputs and `manifest.json` are in `data/video/VIDEO_ID/portrait/`. Existing files from the other mode are retained but are not listed in the active manifest. When switching back to existing online outputs, pass `--force` to the portrait renderer if it reports a conflicting file.

## 11. YouTube authentication and upload

1. Place your Google Cloud OAuth Desktop client JSON at `secrets/youtube-client-secret.json`, then authorize your target YouTube channel (stores token in `secrets/youtube-token.json`):

```bash
./venv/bin/python scripts/youtube_auth.py
```

When Google asks you to choose an account/channel, select your **target Brand Account channel** rather than your personal named profile. Verify which channel is bound to the saved token at any time:

```bash
./venv/bin/python scripts/youtube_auth.py --check
```

2. Upload generated videos (defaults to `private` and uploads both landscape and portrait parts):

```bash
# Dry run first
./venv/bin/python scripts/upload_youtube.py --video-id VIDEO_ID --dry-run

# Upload (local)
./venv/bin/python scripts/upload_youtube.py --video-id VIDEO_ID

# Upload (Docker)
docker compose run --rm pipeline python scripts/upload_youtube.py --video-id VIDEO_ID
```

If the English title is not cached, the upload (including a dry run) uses the configured Gemini translation model
and requires `GEMINI_API_KEY`. A dry run previews the translation without saving it. To use your own final
title instead, pass `--title "Your title"`; it is not translated and does not replace stored story metadata.
Shorts retain their ` | Part N` suffix, and titles are sanitized and shortened as needed for YouTube.

```bash
./venv/bin/python scripts/upload_youtube.py --video-id VIDEO_ID --title "Your title"
# Or pass the title to automatic upload when launching the pipeline:
./run_pipeline.sh "https://www.youtube.com/watch?v=VIDEO_ID" --title "Your title"
```

The pipeline title override applies to uploads; other pipeline stages, including image and story metadata
generation when their outputs are missing, still run as usual.

Set `youtube.expected_channel_id` in `config/settings.json` to block accidental uploads to the wrong channel, and set `youtube.auto_upload` to `true` if you want `run_pipeline.py` to upload automatically at the end.

The generated landscape video must be uploaded before its Shorts; the uploader includes its URL in each Short's description. Shorts description URLs are not clickable. For a clickable link, after upload open YouTube Studio → Content → each Short → Related Video, select the generated landscape video, and save. This requires advanced feature access and the full video must be public or unlisted; the default upload privacy is private, so change its visibility when ready. See [YouTube's instructions](https://support.google.com/youtube/answer/14075157). This Related Video step is manual.

If an already-uploaded opening Short is re-rendered, the uploader detects the changed file and stops instead of silently reusing the old upload. To re-upload just the portrait videos, use `--format portrait --force`; this creates new YouTube uploads.

## 12. Story-first fiction pipeline

Create a 30+ minute long-form Marathi narration and Hindi subtitle/script package
directly from a premise:

```bash
./run_story_pipeline.sh "A lonely lighthouse keeper discovers that tomorrow's ships are sending warnings to the past."
# or
./run_story_pipeline.sh --premise-file input/my-premise.txt --target-minutes 35
```

The ID is deterministic (`story-...-offline`), so rerunning the same premise and
duration resumes the same job. `--dry-run` prints the complete plan without
creating a job, calling Gemini, or loading models.

There are two explicit review gates. The first run generates a structured
Marathi/Hindi script and stops. Review and edit:

- `data/stories/<id>/story.json`
- `data/stories/<id>/script-mr.txt`
- `data/stories/<id>/script-hi.txt`

Rerun the same command with `--approve script`. After character references are
generated, the pipeline stops again; inspect `data/stories/<id>/references/` and
rerun with `--approve references`. The markers are content-signature aware, so
manual edits invalidate approval. Both gates can be approved together only after
their artifacts already exist:

```bash
./run_story_pipeline.sh --premise-file input/my-premise.txt --approve script
# later
./run_story_pipeline.sh --premise-file input/my-premise.txt --approve references
```

Stages are: outline and per-chapter Gemini script; script approval; story bible
and local character references; references approval; local Marathi TTS; indexed
Hindi SRT aligned to the actual TTS utterance timeline; local scene prompts and
FLUX keyframes; YouTube metadata; optional LTX hero motion; landscape render and
verification; dedicated trailer narration/render; and a 1280x720 thumbnail.
Per-chapter script progress, TTS chunks, image sidecars, subtitle progress, and
hero-clip signatures make each interrupted stage resumable.

The default visual mode is intentionally hybrid: Ken Burns keyframes for the
whole long video, with at most four Gemini-marked hero scenes using
`--hero-clips 4`. Set `--hero-clips 0` for keyframes only. Full-scene I2V is not
attempted because it is both unnecessarily expensive and unsuitable for
30-minute T4 generation. The measured T4 profile (15 GiB VRAM, 50 GiB RAM) is
the target: FLUX is approximately 25 seconds/image after model loading, while a
17-frame 512x320 LTX clip is approximately 24 seconds. LTX requires at least
8 GiB free VRAM and uses float16, CPU offload, 8 distilled steps, and a 512x320
canvas. The model-specific license/threshold warning is recorded in
`data/stories/<id>/hero-clips/manifest.json`; the pipeline does not certify
unrestricted commercial use.

Run a one-clip benchmark without dependencies being added to the normal
pipeline:

```bash
./venv-offline/bin/python scripts/bench_video.py --dry-run
./venv-offline/bin/python scripts/bench_video.py --image path/to/reference.png
```

Primary outputs are:

- job: `data/jobs/<id>.json`
- editable scripts, subtitles, approvals, trailer, and hero manifests:
  `data/stories/<id>/`
- story/scene images and thumbnail: `data/images/<id>/`
- verified main video: `data/video/<id>/landscape.mp4`
- verified trailer: `data/stories/<id>/trailer/trailer.mp4`

YouTube metadata includes title limits, tags, chapter times based on the actual
rendered duration, an AI/synthetic visuals disclosure, a 15–60 second Marathi
hook, and a thumbnail prompt. Upload is deliberately disabled in this flow;
review every generated artifact and the relevant TTS/image/video model licenses
before publishing.

## 12. Local image generation on a Google Cloud GPU VM

Images can be generated locally with FLUX.1-schnell (Apache-2.0, not gated) instead of the paid Gemini image API. Title and visual-prompt text still use Gemini; TTS is unchanged.

Select the backend in `config/settings.json` (`images.backend`: `"gemini"` or `"local"`), or per run with `IMAGE_BACKEND=local` / `--image-backend local`. Local mode needs a CUDA GPU and fails with a clear error otherwise.

Recommended VM: `g2-standard-8` (1x NVIDIA L4 24 GB, 8 vCPU, 32 GB RAM), 200 GB `pd-balanced` boot disk, Ubuntu 22.04 with the Deep Learning VM image (CUDA/driver preinstalled). Use Spot provisioning and stop the VM when idle.

```bash
gcloud compute instances create marathi-gpu \
  --zone=asia-southeast1-b \
  --machine-type=g2-standard-8 \
  --accelerator=type=nvidia-l4,count=1 \
  --image-family=common-cu124-ubuntu-2204-py310 \
  --image-project=deeplearning-platform-release \
  --boot-disk-size=200GB --boot-disk-type=pd-balanced \
  --maintenance-policy=TERMINATE \
  --provisioning-model=SPOT --instance-termination-action=STOP \
  --metadata=install-nvidia-driver=True
```

Pick any zone that has L4 capacity (`gcloud compute accelerator-types list --filter="name=nvidia-l4"`). Then on the VM:

```bash
sudo apt-get install -y ffmpeg
./setup.sh
./venv/bin/python -m pip install -r config/requirements-local-image.txt
IMAGE_BACKEND=local ./run_pipeline.sh "https://www.youtube.com/watch?v=VIDEO_ID"
```

Model weights (~34 GB) download once into `models/image/`; keep them on the persistent disk. The model uses CPU offload by default to fit 24 GB; set `images.cpu_offload` to `false` on 40 GB+ GPUs (A100) for speed. Whisper can also use the GPU by setting `transcription.device` to `cuda` and `compute_type` to `float16`.

## 13. Current scope

The pipeline produces a full-length 480p landscape MP4 plus opening 480x854 portrait Shorts with Marathi narration, alongside landscape and portrait artwork, with optional YouTube upload.

## 14. Local voice and multi-scene images

The separate offline-generation flow keeps Gemini for translation, Marathi script refinement, titles and scene prompts.
It uses local Indic Parler-TTS and FLUX.1-schnell for narration and scene images, then renders animated stills with
crossfades. **The complete workflow is not air-gapped**: source download, Gemini and optional YouTube upload require
internet access. Local model inference uses cached files with Hugging Face offline mode enabled.

The target is Linux with an NVIDIA GPU of approximately 24 GB VRAM, 32 GB RAM, Python 3.10, a CUDA 12.4-compatible
driver and substantial free disk space. The T4 profile has been verified on a 15 GB Tesla T4 with CPU offloading and
NF4 quantization. Listen to the samples and check model and reference-voice licenses before publishing or monetizing.

For an NVIDIA T4 (16 GB VRAM), use a machine with substantial system RAM (52 GB recommended) and set the profile
**before running setup**, by adding `"gpu": {"profile": "t4"}` inside the existing `"offline"` object in
`config/settings.json`. The T4 profile uses float16, NF4 quantization, CPU offloading, 1024x576 / 576x1024
images and a 12 GiB free-VRAM preflight. Existing explicit offline settings override profile defaults. Model loading,
memory use, image quality and runtime on T4 are **unverified**; float16 can affect image quality. If setup, loading or
generation fails or runs out of memory, report the error rather than assuming this profile guarantees a fit.

```bash
# On the target machine, with internet access:
cp .env.example .env
# Edit .env and set GEMINI_API_KEY and an authorized HF_TOKEN.
# For gated TTS access, accept/request access at:
# https://huggingface.co/ai4bharat/indic-parler-tts
./setup_offline.sh

# Test voice and image settings, then review output/tts-test/ and output/image-test/:
./venv-tts/bin/python scripts/bench_tts.py
./venv-offline/bin/python scripts/bench_images.py

# Preview without downloading or running models:
./venv-offline/bin/python scripts/run_pipeline_offline.py "https://www.youtube.com/watch?v=VIDEO_ID" --dry-run

# Start the full flow in the background:
./run_pipeline_offline.sh "https://www.youtube.com/watch?v=VIDEO_ID"
```

The setup uses separate `venv-offline` and `venv-tts` environments because Parler-TTS pins an older Transformers
version. `setup_offline.sh` loads `.env`, checks the GPU profile, installs matching CUDA 12.4 PyTorch and torchaudio
packages, validates dependencies, and caches the pinned default primary models under `models/tts`, `models/image` and
`models/faster-whisper`. It does not install or download the gated IndicF5 fallback. If setup fails on a dependency,
driver or model download, correct the reported error before running the pipeline.
The benchmark outputs must be reviewed by a native Marathi listener and for visual quality. Gender selection is a
pitch heuristic, not a reliable gender detector; set an explicit voice when it chooses poorly.

Override only the needed values in the `offline` object of `config/settings.json`. For example:

```json
{
  "offline": {
    "tts": {"gender": "female", "speech_speed": 1.0},
    "scenes": {"seconds_per_image": 30},
    "images": {"quantization": "nf4", "cpu_offload": false},
    "render": {"workers": 2, "transition_seconds": 0.8}
  }
}
```

The example is an excerpt: preserve the other top-level settings when editing the actual file. When
`offline.tts.speech_speed` is `null`, `output.speech_speed` applies; the existing value of 1.625 may be too fast for
local speech. The default opening scene target is 10 seconds, followed by 25 seconds. Scene durations follow utterance
boundaries and may exceed the configured maximum when a single utterance or the final tail cannot be split. Rendering
defaults to 854x480 landscape and 480x854 portrait. Opening Shorts cut at 30-second boundaries even within scenes.
In `"full"` portrait mode, 2–3 minute parts cut at scene boundaries; if no valid boundary fits, rendering fails
rather than silently dropping audio.

Outputs use `VIDEO_ID-offline`: see `data/jobs/VIDEO_ID-offline.json`, `data/audio/VIDEO_ID-offline/`,
`data/images/VIDEO_ID-offline/` and `data/video/VIDEO_ID-offline/`. Source transcript and Gemini translation/refinement
files are shared with the online flow. Do not run both flows concurrently for the same source. The offline GPU lock
coordinates offline jobs only; it does not reserve the GPU from the online local-image backend or other processes.
Repeat the same command to resume. Image sidecars allow individual scenes to be regenerated; scene-setting changes
rebuild prompts and affected images. TTS refuses to reuse progress when its script, voice, speed or model changes:
preserve or move the old offline audio directory before starting a new version. Forced reruns of existing shared
transcription/translation/refinement files are refused to avoid overwriting online outputs.

`youtube.auto_upload` applies to both flows and is `false` in the default configuration. To inspect an offline upload
without publishing:

```bash
./venv-offline/bin/python scripts/upload_youtube.py --video-id VIDEO_ID-offline --dry-run
```

The model cards identify Indic Parler-TTS and FLUX.1-schnell as Apache-2.0. The optional gated IndicF5 model reports
MIT terms but also requires a separately licensed reference voice and additional dependencies. License review and
approval have not been completed; see `config/offline-models.lock.json`. YouTube policies and source-material rights
also apply.


# Offline Pipeline: Agent Execution Plan

Goal: add a second flow, `run_pipeline_offline.sh` + `scripts/run_pipeline_offline.py`, beside the existing
`run_pipeline.sh`. It uses local models for **voice** and **images**, makes **several images per video**, and renders
them with **Ken Burns** motion and crossfades. **Translation, script refinement, story bible and scene prompts stay on
Gemini only** (no local LLM). The online flow must keep working unchanged.

Target machine: Linux, NVIDIA GPU >= 24 GB VRAM, ~32 GB RAM. The dev box has only an MX230 (2 GB), so GPU work cannot
run there. Tasks tagged **[GPU]** are written and unit-tested with mocks on the dev box, then verified by a human on
the target machine in Phase B.

---------------------------------------------------------------------------------------------------

## 0. Rules for the executing agent (read first)

1. **Do not change online behaviour.** Allowed edits to existing files are only those listed in section 3
   ("Modified files"). Every edit must be additive with unchanged defaults.
2. Follow the repo style: flat `scripts/`, `argparse` CLIs, atomic writes (`tmp` + `replace`), `common.resolve_binary`
   for ffmpeg/ffprobe, the `SCRIPTS_DIR` `sys.path` pattern, minimal comments, no secrets in code.
3. Heavy imports (`torch`, `diffusers`, `parler_tts`, `transformers`, `bitsandbytes`) must be **lazy** (inside
   functions or constructors), so the unit tests run without a GPU and without those packages installed.
4. Tests use `unittest` in `tests/`, in the style of `tests/test_image_model.py` and `tests/test_narration.py`
   (inject fake modules via `sys.modules` / `patch.dict`). Run them with:
   `venv/bin/python -m unittest discover -s tests` (the full suite must pass after every task, including the existing tests).
5. One task = one small commit. Commit message ends with the trailer
   `Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>`. Do not push.
6. **Stop and ask the user (do not guess)** at the human gates **H1-H3** in section 5. They need licenses checked or
   audio and images judged by a person.
7. Do not commit anything under `models/`, `data/`, `venv-offline/`, or `.env*` (check `.gitignore`).
8. Do not invent model facts. Where the plan says "verify", read the model card or repo at implementation time, record
   the result in `config/offline-models.lock.json`, and pin revision SHAs.

## 1. Decisions already made

| Topic | Decision |
|---|---|
| Text steps | **Gemini only**: reuse existing `translate.py` and `refine_marathi.py` unchanged; new story-bible and scene-prompt stages also use Gemini (`settings.models.refinement`, key `GEMINI_API_KEY`). No local LLM. |
| TTS | Primary **Indic Parler-TTS** (`ai4bharat/indic-parler-tts`); fallback **IndicF5** (`ai4bharat/IndicF5`); `facebook/mms-tts-mar` only as a dev/CI engine (CC-BY-NC, never for published output). Final pick after bake-off (gate H2). |
| Voice | `gender: "auto"`: estimate narrator gender from the source audio's median F0, map to a configured speaker. Config override allowed. |
| Images | **FLUX.1-schnell** (Apache-2.0), 4 steps, `guidance_scale=0.0`, 1344x768 and 768x1344, separate generation per orientation, same seed per scene, NF4 quantized transformer by default (benchmarked in G3). |
| Scenes | One image per scene; `seconds_per_image` default 25 (min 15, max 35); optional front-loaded shorter scenes. |
| Render | Per-scene `zoompan` clips (pre-upscaled), chained `xfade`, integer-frame timeline, 480p by default (854x480 / 480x854, same as online). |
| Output IDs | Working ID `work_id = "<video_id>-offline"` for `data/audio`, `data/images`, `data/video`, `data/jobs`. Transcripts and translations stay keyed by the real video ID and are shared with the online flow. |
| Upload | Kept, optional, off by default (`youtube.auto_upload`). `upload_youtube.py --video-id <video_id>-offline` works unchanged because it reads `data/jobs/<work_id>.json -> outputs.refinement`. |
| Env | Separate `venv-offline` (installs `config/requirements-lock.txt` first, then GPU packages). `offline.python` map lets a stage use a different interpreter if `parler-tts` conflicts with other packages. |
| GPU safety | Each GPU stage runs as its own subprocess (VRAM freed on exit), takes the `data/gpu.lock` file lock, and asserts free VRAM on entry. |

## 2. Facts about the existing repo (verified)

- `scripts/run_pipeline.py` exposes importable helpers: `run_command(command, stage, job, job_path)`,
  `skip_stage`, `save_job`, `exists`, `portrait_complete`, constants `ROOT`, `JOBS`, `PYTHON`. Importing it has no
  side effects. `run_command` returns `(video_id, audio_path)` metadata only from lines `PIPELINE_METADATA|k|v`.
- Stages `download_audio.sh`, `transcribe.py`, `translate.py`, `refine_marathi.py` write
  `data/transcripts/<stem>.txt`, `data/translations/<stem>_marathi.txt`, `..._marathi_refined.txt`
  (`stem` = audio file stem, which contains the real video ID). `translate.py` and `refine_marathi.py` run at import
  (module-level Gemini client); **call them only as subprocesses**.
- `scripts/narration.py` provides `split_chunks`, `split_passages`, `file_hash`, and imports `google.genai` at top
  level (installed in the lock file, fine; mock it in tests).
- `scripts/render_portrait.py` is importable (`plan_segments`, `detect_silences`, `get_audio_duration`,
  `find_font_file`, `escape_drawtext`); `scripts/render_landscape.py` runs at import (do not import it).
- `scripts/verify_video.py` defaults to 854x480 and a 2 s tolerance; portrait verification uses `--manifest`.
- `scripts/upload_youtube.py` needs: `data/images/<id>/story_metadata.json` (`marathi_title`),
  `data/video/<id>/landscape.mp4`, `data/video/<id>/portrait/manifest.json` (+ parts), optional thumbnail
  `data/images/<id>/landscape.png`, and `data/jobs/<id>.json`.
- `scripts/local_image.py`: `LocalImageGenerator(cfg).generate(prompt, orientation, out_path, seed_offset=0)`,
  used by `generate_story_images.py`; keep this signature working.
- ffmpeg in `bin/` has `zoompan`, `xfade`, `h264_nvenc`. Existing narrations are 577-4094 s (23-164 scenes at 25 s).

## 3. File layout

**New**

```
run_pipeline_offline.sh
setup_offline.sh
config/requirements-offline.txt          # -r requirements-local-image.txt, bitsandbytes, soundfile, numpy, huggingface_hub[cli]
config/requirements-offline-tts.txt      # parler-tts (git, pinned), IndicF5 deps (pinned); see T13
config/offline-models.lock.json          # id, kind, revision SHA, license, commercial_ok (null until verified)
docs/offline-pipeline-plan.md            # this file
scripts/offline_config.py
scripts/gpu.py
scripts/scene_planner.py
scripts/kenburns.py
scripts/render_offline.py
scripts/tts_normalize.py
scripts/voice_select.py
scripts/local_tts.py
scripts/generate_tts_offline.py
scripts/story_bible.py
scripts/scene_prompts.py
scripts/generate_scene_images.py
scripts/run_pipeline_offline.py
scripts/bench_tts.py                     # [GPU] bake-off
scripts/bench_images.py                  # [GPU] bake-off
tests/test_offline_config.py
tests/test_gpu.py
tests/test_scene_planner.py
tests/test_kenburns.py
tests/test_render_offline.py
tests/test_tts_text.py                   # normalize + voice_select
tests/test_offline_tts.py
tests/test_offline_text_stages.py        # story_bible + scene_prompts
tests/test_offline_images.py
tests/test_run_pipeline_offline.py
```

**Modified (additive only)**: `config/settings.json` (new `offline` block), `scripts/local_image.py`,
`scripts/verify_video.py` (`--tolerance`, default 2.0), `scripts/common.py` (`ffprobe_duration`, `load_settings`),
`README.md`, `commands.txt`, `.gitignore` (`venv-offline/`).

**Data layout for a job** (`work_id = <video_id>-offline`):

```
data/audio/<work_id>/utt/utt-00001.wav ... tts-progress.json  timeline.json  marathi-full.wav
data/images/<work_id>/story_metadata.json  scenes.json  scenes/{landscape,portrait}/scene-0001.png (+ .json sidecar)
                      landscape.png portrait.png   (copies of scene 1: thumbnail + orchestrator check)
data/video/<work_id>/landscape.mp4  portrait/part-N.mp4  portrait/manifest.json  _clips/<orientation>/clip-*.mp4
data/jobs/<work_id>.json            data/jobs/pending-offline.json (only while downloading)
data/gpu.lock
```

## 4. Contracts (interfaces and schemas)

### 4.1 `settings.json` -> `offline` (defaults live in `offline_config.DEFAULTS`; the file may override any key)

```jsonc
"offline": {
  "python": {},                                   // optional per-stage interpreter, e.g. {"tts": "venv-tts/bin/python"}
  "tts": {
    "engine": "indic_parler",                     // indic_parler | indicf5 | mms (dev only)
    "model": "ai4bharat/indic-parler-tts",
    "gender": "auto",                             // auto | female | male
    "speakers": {"female": "Sunita", "male": "Sanjay"},   // verify names on the model card (H2)
    "description": "<English style description used by Parler>",
    "dtype": "bfloat16", "seed": 1234, "sample_rate": 44100,
    "max_chars_per_utterance": 220,
    "sentence_pause_ms": 280, "paragraph_pause_ms": 650,
    "speech_speed": null,                         // null -> output.speech_speed; allowed 0.5-2.0
    "target_rms_dbfs": -20, "max_retries": 3,
    "qa": {"min_cps": 5, "max_cps": 30},          // chars/sec on pre-tempo audio; calibrate in G2
    "reference_audio": null, "reference_text": null     // IndicF5 only
  },
  "images": {
    "model": "black-forest-labs/FLUX.1-schnell", "steps": 4, "guidance_scale": 0.0,
    "max_sequence_length": 256, "dtype": "bfloat16",
    "quantization": "nf4",                        // nf4 | int8 | none (fp8 optional, only if torchao is installed)
    "cpu_offload": false, "orientation_strategy": "separate",
    "sizes": {"landscape": [1344, 768], "portrait": [768, 1344]},
    "seed": 12345, "style_prompt": "cinematic realistic photography, natural light, rich detail, consistent color grade"
  },
  "scenes": {"seconds_per_image": 25, "min_seconds": 15, "max_seconds": 35,
             "prefer_paragraph_breaks": true,
             "front_load": {"first_seconds": 60, "seconds_per_image": 10},
             "prompt_batch": 6, "bible_chunk_chars": 12000},
  "render": {"fps": 30, "transition": "xfade", "transition_seconds": 0.8,     // xfade | cut
             "zoom": {"rate_per_sec": 0.004, "max": 1.2, "pan_zoom": 1.12, "easing": "smooth"},
             "upscale_factor": 3, "encoder": "libx264", "preset": "veryfast", "crf": 20,
             "workers": 4, "merge_batch": 8,
             "landscape_size": [854, 480], "portrait_size": [480, 854]},
  "gpu": {"min_free_vram_gb": 20}
}
```

`offline_config.py` API: `load_offline(settings: dict) -> dict` (deep-merge over `DEFAULTS`, validate ranges, raise
`ValueError` with the key name), `stage_signature(stage: str, config: dict, inputs: list[Path], extra: dict | None) -> str`
(sha256 hex over canonical JSON of config + file content hashes + extra), `work_id(video_id) -> str`.

### 4.2 `timeline.json` (TTS output, times in seconds, sample-exact)

```json
{"version": 1, "sample_rate": 44100, "speech_speed": 1.0, "total_samples": 0, "total_seconds": 0.0,
 "engine": "indic_parler", "voice": "Sunita",
 "utterances": [{"index": 0, "paragraph": 0, "text": "...", "start": 0.0, "end": 3.2}]}
```

Rules: pauses are inserted after every utterance except the last (`paragraph_pause_ms` if the next utterance starts a
new paragraph, else `sentence_pause_ms`). `start`/`end` are measured on the final, post-tempo samples. Frames:
`total_samples == final wav frames` exactly.

### 4.3 `scenes.json`

```json
{"version": 1, "video_id": "<work_id>", "total_seconds": 0.0,
 "scenes": [{"index": 0, "start": 0.0, "end": 24.8, "utterances": [0, 7], "text": "...",
             "prompt": null, "characters": [], "shot": null, "summary": null}]}
```

`utterances` is the inclusive index range. Scene 0 starts at 0.0 and each scene ends where the next starts. The last
scene ends at `total_seconds`. `prompt`, `characters`, `shot` and `summary` are filled by `scene_prompts.py`.

### 4.4 `story_metadata.json` (superset of the online file; upload and orchestrator read `marathi_title`)

```json
{"video_id": "<work_id>", "marathi_title": "...", "title_language": "mr", "title_source": "refined_marathi_story",
 "prompt_model": "<gemini model>", "style_prompt": "...",
 "characters": [{"id": "c1", "name": "...", "visual": "..."}], "locations": [{"id": "l1", "visual": "..."}]}
```

### 4.5 Scene image sidecar `scene-0001.json`

`{"prompt": "...", "seed": 12346, "size": [1344, 768], "model": "...", "revision": "...", "steps": 4, "quantization": "nf4"}`.
The image is regenerated only if the sidecar differs from the expected values or the PNG is missing.

### 4.6 Frame math (`kenburns.plan_clips`) - must be exact

```
N   = round(total_seconds * fps)                      # total frames
B_0 = 0,  B_k = round(scene_k_start * fps),  B_S = N  # strictly increasing; require B_{k+1}-B_k >= o + 2
o   = transition frames: even integer = 2*round(transition_seconds*fps/2) (0 for "cut"),  h = o/2
clip k covers frames [B_k - hl, B_{k+1} + hr)  with hl = h if k > 0 else 0, hr = h if k < S-1 else 0
frames_k = B_{k+1} - B_k + hl + hr
merging a sequence of known-length streams with overlap o: out = sum(frames) - (n-1)*o
xfade offset (seconds) when joining accumulated stream (length L frames) with the next: (L - o) / fps
```

Invariant (unit test): merging all clips gives exactly `N` frames; the crossfade at each join is centred on `B_k`.
The same formula applies to hierarchical batch merges (merge groups of `merge_batch`, then merge the group outputs).
A portrait part calls `plan_clips` with part-local boundaries (so part edges have no half overlap).

### 4.7 Ken Burns filter (per scene clip, one ffmpeg call)

Input is a single still (`-i scene.png`, no `-loop`). Chain:

```
scale=W*u:H*u:flags=lanczos:force_original_aspect_ratio=increase,crop=W*u:H*u,
zoompan=z='<z>':x='<x>':y='<y>':d=<frames>:s=<W>x<H>:fps=<fps>,
setsar=1,format=yuv420p
```

`u = upscale_factor`. Progress `p = on/(frames-1)`, eased `e = p*p*(3-2*p)` when `easing == "smooth"`.

- zoom_in: `z = 1 + (zmax-1)*e`; zoom_out: `z = zmax - (zmax-1)*e`; `zmax = min(zoom.max, 1 + rate_per_sec*scene_seconds)`.
- pan_right / pan_left: fixed `z = pan_zoom`, `x` moves between `0` and `iw-iw/zoom`, `y = (ih-ih/zoom)/2`.
- zoom keeps the centre: `x = iw/2-iw/zoom/2`, `y = ih/2-ih/zoom/2`.
- Motion for scene `i` cycles `[zoom_in, pan_right, zoom_out, pan_left]` (deterministic; `kenburns.motion_for(i)`).
- Encode intermediates at crf 12 / `ultrafast` (or `h264_nvenc` if configured). Clips are cached with a hash sidecar
  (scene PNG hash, frames, size, motion, zoom config); a changed hash re-renders only that clip.

---------------------------------------------------------------------------------------------------

## 5. Task list

Dependencies are in brackets. Tasks with no dependency between them can run in parallel.

### Phase A: build and unit-test (dev box, no GPU needed)

**T01 - Config, signatures, shared helpers** [-]
Files: `scripts/offline_config.py`, `config/settings.json`, `scripts/common.py`, `.gitignore`, `tests/test_offline_config.py`.
Do: implement section 4.1 API; add the `offline` block to `settings.json` with the section 4.1 values; add
`ffprobe_duration(path) -> float` and `load_settings() -> dict` to `common.py`; add `venv-offline/` to `.gitignore`.
Accept: missing keys get defaults; bad values (e.g. `speech_speed` 3, `min_seconds > max_seconds`) raise `ValueError`;
signature changes when the config or an input file changes and is stable otherwise.
Verify: `venv/bin/python -m unittest tests.test_offline_config -v`, then the full suite.

**T02 - GPU helpers** [T01]
Files: `scripts/gpu.py`, `tests/test_gpu.py`.
API: `release(*objs)` (del refs, `gc.collect()`, and if torch is present `cuda.synchronize()`, `empty_cache()`,
`ipc_collect()`); `free_vram_gb() -> float | None` (torch `mem_get_info`, fallback `nvidia-smi`); `assert_free_vram(min_gb)`
(raise `RuntimeError` naming processes from `nvidia-smi --query-compute-apps` when short; no-op with a warning if no GPU
tooling and `OFFLINE_ALLOW_NO_GPU=1`); `peak_vram_gb()`; context manager `gpu_lock(path=data/gpu.lock)` using `fcntl.flock`
that blocks with a log line while another stage holds it; helper `stage_main_guard(min_gb)` that combines lock + assert.
Accept: with fake `torch`/`subprocess`, errors name the culprit processes; lock is exclusive across two processes.

**T03 - Scene planner** [T01]
Files: `scripts/scene_planner.py`, `tests/test_scene_planner.py`.
API: `plan_scenes(utterances, total_seconds, scenes_cfg) -> list[dict]` (section 4.3 scene dicts without prompts).
Algorithm (deterministic): scene start `s`; candidate cuts are the starts of each next utterance (and `total_seconds`).
Target `T` is `front_load.seconds_per_image` while `s < front_load.first_seconds`, else `seconds_per_image`. A candidate
is valid if `min <= cut - s <= max`. Choose the valid candidate minimising `abs(dur - T) - (0.2*T if it ends a paragraph and
prefer_paragraph_breaks else 0)`. If none is valid, cut at the first candidate `>= min` (log a warning). If the remainder
after the chosen cut is `< min`, extend this scene to `total_seconds`.
Also: `write_scenes_json(path, work_id, scenes, total_seconds)` and `load_scenes_json(path)`.
Accept (tests): durations sum to `total_seconds` exactly; no scene shorter than `min` except when the whole audio is
shorter; paragraph preference works; front-load produces shorter early scenes; a 4094 s timeline plans in under 1 s.

**T04 - Ken Burns math and filter builders** [T01]
Files: `scripts/kenburns.py`, `tests/test_kenburns.py`.
API: `plan_clips(boundaries_frames, total_frames, overlap_frames) -> list[dict]`, `merge_offsets(lengths, overlap, fps)`,
`group_batches(items, size)`, `motion_for(index)`, `build_zoompan_filter(width, height, frames, fps, motion, zmax, cfg)`,
`build_xfade_filter(n, offsets, overlap_s)`. Pure functions, no I/O.
Accept: section 4.6 invariants hold for random boundaries (property-style test with fixed seeds), including hierarchical
merging; the filter strings contain no `NaN`, quote safely, and match golden strings for each motion.

**T05 - Offline renderer** [T03, T04]
Files: `scripts/render_offline.py`, `tests/test_render_offline.py`.
CLI: `--video-id <work_id> --orientation landscape|portrait --audio <wav> --scenes <scenes.json> --scenes-dir <dir>
--output <mp4> | --output-dir <dir> [--force] [--workers N]`.
Do: build per-scene clips in a `ProcessPoolExecutor(workers)` with hash-cached sidecars; merge by batches of
`merge_batch` using chained `xfade` (or concat for `cut`), intermediates at crf 12; final encode with the configured
encoder, `-r fps`, `format=yuv420p`; mux AAC 128k from the narration with `-t total_seconds`.
Landscape: one video `landscape.mp4`. Portrait: reuse `render_portrait.plan_segments` and `detect_silences`, then
**snap each cut to the nearest scene boundary inside the min/max window** (parts are whole scenes); render each part with
its own `plan_clips`, the `Part N` drawtext label (reuse `find_font_file`, `escape_drawtext`), a 20 ms audio fade in/out,
audio sliced with `-ss/-t`; write `manifest.json` in exactly the existing schema (`parts[].filename/start_seconds/
end_seconds/duration_seconds`, `width`, `height`, `total_duration_seconds`). Skip existing parts unless `--force`.
Accept (tests; uses the real `bin/ffmpeg` and is skipped if absent): synthetic 4 stills + 12 s sine audio -> output
duration within 1 frame of the audio, correct size and codec; a second run reuses cached clips; changing one still re-renders
only its clip; portrait manifest passes `verify_video.py --manifest`.
Verify: a manual 30 s render is visually checked in G4.

**T06 - Text normalisation and voice selection** [T01]
Files: `scripts/tts_normalize.py`, `scripts/voice_select.py`, `tests/test_tts_text.py`.
`normalize(text) -> str`: Devanagari digits/ASCII digits -> Marathi words (implement a small table-based converter for
0-99999; no new heavy dependency), strip markdown/bullets/emoji/URLs, normalise quotes and ellipses, collapse whitespace.
Version constant `NORMALIZER_VERSION`.
`estimate_median_f0(path) -> float | None`: decode with ffmpeg to 16 kHz mono PCM, gate frames by RMS, autocorrelation
pitch per 40 ms frame (numpy only), median of voiced frames. `pick_gender(f0, threshold=165.0) -> "male"|"female"|"unknown"`.
Accept: numerals and mixed text normalise as specified; synthetic 120 Hz and 220 Hz sine/harmonic signals classify as male
and female; silence returns `None`.

**T07 - TTS engines** [T01, T02]  **[GPU]**
Files: `scripts/local_tts.py`, `tests/test_offline_tts.py` (shared with T08).
Interface: `class TTSEngine: name; sample_rate; synthesize(text, *, voice, seed) -> numpy float32 mono; close()`.
`make_engine(cfg) -> TTSEngine` factory. Engines: `IndicParlerEngine` (Parler description = configured description plus
the named speaker; Devanagari prompt; fixed seed via `torch.manual_seed`; bf16; `local_files_only=True`, `cache_dir=models/tts`),
`IndicF5Engine` (reference audio + transcript; `trust_remote_code` allowed only with a pinned revision from the lock
file), `MmsEngine` (dev only; prints a "non-commercial" warning), `FakeEngine` (deterministic sine whose length is
proportional to text length; used by tests and `--engine fake`). Read the model cards at implementation time for exact
loading code and speaker names; do not guess.
Accept: with fake `torch`/`parler_tts` modules the factory returns the right class and passes dtype/seed/voice; `close()`
calls `gpu.release`.

**T08 - TTS stage** [T06, T07]  **[GPU]**
Files: `scripts/generate_tts_offline.py` (+ tests in `tests/test_offline_tts.py`).
CLI: `<refined.txt> --video-id <work_id> [--source-audio <wav>] [--engine X] [--voice V] [--speed S] [--limit-seconds N] [--output-dir]`.
Flow: `split_chunks` (paragraphs) -> sentences via `split_passages` with the limit lowered to
`max_chars_per_utterance` (split on `।.!?`, then on commas/space as a last resort) -> `normalize`; resolve voice
(`--voice` > config speaker > `pick_gender` of the source audio -> `speakers[gender]`; fall back to female with a warning); for each utterance:
synthesize with seed `base + index` -> trim leading/trailing silence (< -45 dBFS, keep 80 ms) -> RMS-normalise to
`target_rms_dbfs` with a -1 dBFS peak limiter -> QA gate on chars/sec (retry with a new seed up to `max_retries`, else
fail the stage with the utterance index) -> apply `atempo` through ffmpeg when speed != 1.0 -> write `utt-NNNNN.wav`
atomically and record it in `tts-progress.json` (signature = config + source hash + normaliser version + model revision;
mismatch -> refuse, as `generate_tts.py` does). Finish by concatenating utterances plus pauses sample-exactly with the
`wave` module into `marathi-full.wav` and write `timeline.json` (4.2). `--limit-seconds` stops after N seconds of audio (for sampling).
Always wrap the engine in `gpu.gpu_lock` + `assert_free_vram` and call `engine.close()`.
Accept (fake engine): resume skips finished utterances; a bad-duration utterance retries then fails clearly; the sum of
utterance + pause samples equals `total_samples`; speed 1.5 shortens durations and the timeline matches the final wav
length exactly; no network access is attempted (`HF_HUB_OFFLINE` set in the test environment).

**T09 - Gemini story bible and scene prompts** [T03]
Files: `scripts/story_bible.py`, `scripts/scene_prompts.py`, `tests/test_offline_text_stages.py`.
Both use Gemini like the existing scripts: `load_dotenv`, `genai.Client(api_key=GEMINI_API_KEY)`,
`settings["models"]["refinement"]`, `response_mime_type="application/json"`. Mock `google.genai` in tests.
`story_bible.py --source <refined.txt> --video-id <work_id>`: map step per `bible_chunk_chars` chunk
(`{characters, locations, setting}`), then one reduce call that merges them and produces `marathi_title` (same rules as in
`generate_story_images.py`) and `style_prompt`. Cache each call in `bible-progress.json`; write `story_metadata.json` (4.4).
`scene_prompts.py --video-id <work_id> --timeline ... --scenes ...`: first run `scene_planner.plan_scenes` if `scenes.json`
does not exist; then for batches of `prompt_batch` scenes call Gemini with `{bible, previous_summary, scenes:[{index,text}]}` and require
`{"scenes":[{"index","prompt","characters":[ids],"shot":"establishing|wide|medium|close|detail","summary"}]}`.
Validate indices, non-empty English prompts, known character IDs; retry twice with backoff; on failure fall back to a template prompt
built from the scene summary. Compose the final prompt in code as
`style_prompt + character visuals for characters present + scene prompt + "No text, captions, logos or watermarks."`,
cut at ~150 words. Write the final prompt into `scenes.json` (resumable: skip scenes that already have a prompt unless the signature changed).
Accept: invalid JSON, missing indices and unknown characters are handled; resume works; prompts never exceed the word cap.

**T10 - Image generator and stage** [T01, T02]  **[GPU]**
Files: `scripts/local_image.py` (extend), `scripts/generate_scene_images.py`, `tests/test_offline_images.py`.
`local_image.py`: accept `quantization` (`nf4`/`int8`/`none`; use diffusers `BitsAndBytesConfig` on the FLUX
transformer, and optionally `text_encoder_2`), `dtype`, `cache_dir` (default `models/image`), `local_files_only` (true when
`HF_HUB_OFFLINE=1`), `sizes`. Add `generate_to(prompt, size, seed, out_path)` and `close()` (calls `pipe.maybe_free_model_hooks()` and
`gpu.release`). Keep the old `generate(prompt, orientation, out_path, seed_offset)` working and the old config keys valid. Look
up the diffusers API of the installed version; do not guess argument names.
`generate_scene_images.py --video-id <work_id> --orientation landscape|portrait|both`: load `scenes.json`; for each scene and orientation, seed =
`images.seed + scene.index`; orientation tail added to the prompt (`landscape`: "Wide cinematic composition."; `portrait`:
"Vertical composition, subject centered."); write the PNG and sidecar (4.5) atomically; skip when the sidecar matches; after
finishing copy scene 0 to `landscape.png`/`portrait.png`; write `image-generation.json`. `gpu_lock` + `assert_free_vram`, `close()` in `finally`.
Accept (fake `diffusers`/`torch`): per-scene seeds and sizes are right; unchanged scenes are skipped; changing one prompt regenerates only that scene; `close()` is called even on error.

**T11 - `verify_video.py --tolerance`** [-]
Add `--tolerance` (float, default `2.0`) used instead of the hard-coded `2`. Add a test that the default is unchanged and a
stricter value fails a 1 s mismatch.

**T12 - Orchestrator and launcher** [T01, T02, T03, T05, T08, T09, T10, T11]
Files: `scripts/run_pipeline_offline.py`, `run_pipeline_offline.sh`, `tests/test_run_pipeline_offline.py`.
`run_pipeline_offline.sh`: same behaviour as `run_pipeline.sh` (nohup, `logs/offline-<tag>.log` and `.pid`, usage message);
prefer `venv-offline/bin/python`, fall back to `venv/bin/python`; export `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`,
`HF_HUB_DISABLE_TELEMETRY=1`, `PYTHONUNBUFFERED=1`, `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`.
`run_pipeline_offline.py <url> [--force STAGES] [--from-stage S] [--formats ...] [--dry-run]`:
import `run_command`, `skip_stage`, `save_job`, `exists`, `portrait_complete` from `run_pipeline`;
`job["flow"] = "offline"`; download via `download_audio.sh` with job path `pending-offline.json`; then `work_id`.
Stages (name -> script -> output); each non-download stage uses `stage_signature` and is skipped only if the output exists **and**
the stored signature matches:

| Stage | Command | Output / skip check |
|---|---|---|
| transcription | `transcribe.py <audio>` | `data/transcripts/<stem>.txt` (existence only) |
| translation | `translate.py <transcript>` (Gemini) | `..._marathi.txt` (existence only) |
| refinement | `refine_marathi.py <translated>` (Gemini) | `..._marathi_refined.txt` (existence only) |
| story_bible | `story_bible.py` | `story_metadata.json` |
| tts | `generate_tts_offline.py ... --source-audio <audio>` | `marathi-full.wav` + `timeline.json` |
| scene_prompts | `scene_prompts.py` | `scenes.json` with all prompts set |
| images | `generate_scene_images.py --orientation both` (or the configured formats) | all scene PNGs + sidecars |
| render | `render_offline.py --orientation landscape` | `landscape.mp4` |
| verification | `verify_video.py --video ... --audio ... --tolerance 0.25` | - |
| render_portrait | `render_offline.py --orientation portrait` | `portrait/manifest.json` (`portrait_complete`) |
| verification_portrait | `verify_video.py --manifest ... --tolerance 0.25` | - |
| youtube_upload | `upload_youtube.py --video-id <work_id>` if `youtube.auto_upload` | - |

Use `offline.python[stage]` if set, otherwise `sys.executable`. Job outputs must include `refinement` (path to the shared
refined file), `story_metadata`, `narration`, `timeline`, `scenes`, `landscape_video`, `portrait_manifest`, so
`upload_youtube.py` works unchanged. Store `signature`, wall time and peak VRAM per stage. Print a license warning if
any model in `config/offline-models.lock.json` that is in use has `commercial_ok != true`. `--dry-run` prints the stage plan
and an estimated scene count and runtime from the transcript and settings, then exits without running anything.
Accept (tests; `run_command` patched): correct order; each stage skipped on a second run; changing `seconds_per_image` re-runs
only `scene_prompts` onward (not TTS); online job file `data/jobs/<video_id>.json` is never read or written;
failure marks the job `failed` with the error.

**T13 - Setup, requirements, model lock** [-]
Files: `setup_offline.sh`, `config/requirements-offline.txt`, `config/requirements-offline-tts.txt`, `config/offline-models.lock.json`.
`setup_offline.sh`: require `nvidia-smi`; choose the PyTorch CUDA wheel index from the driver version (print what it chose);
create `venv-offline`; install `requirements-lock.txt`, torch, `requirements-offline.txt`, `requirements-offline-tts.txt`; create
`models/tts` and `models/image`; download models with `huggingface-cli download --cache-dir`
(use `allow_patterns` to avoid duplicate FLUX weight files; gated models need `HF_TOKEN`); then run an `HF_HUB_OFFLINE=1`
load smoke check. Pin versions only after `pip check` passes. If `parler-tts` conflicts with diffusers/transformers, document it
and create `venv-tts` plus `offline.python.tts` instead (record in the README).
Lock file entries: `{id, kind: tts|image, revision, license, commercial_ok: null, verified_by: null, notes}`.
Accept: `bash -n setup_offline.sh`; `shellcheck` if available; the script is idempotent (second run does nothing destructive).

**T14 - Bake-off scripts** [T07, T10]  **[GPU]**
Files: `scripts/bench_tts.py`, `scripts/bench_images.py`.
`bench_tts.py`: for each engine in `--engines` and each voice, render a fixed set of 10 Marathi passages (short, long, numbers,
English-origin words) to `output/tts-test/<engine>-<voice>/`, and print a table of real-time factor, peak VRAM, and QA chars/sec.
`bench_images.py`: for `--quantization nf4,int8,none --offload on,off`, render 5 fixed prompts in both orientations to
`output/image-test/`, and print seconds per image, peak VRAM, and peak host RSS; skip combinations that run out of memory and record that.
Accept: `--engine fake` / `--dry-run` paths run on the dev box.

**T15 - Documentation** [T12, T13]
README section "Offline flow" (setup, run, config keys, outputs, resume, troubleshooting), additions to `commands.txt`,
and a note that `.env` is still required for Gemini. Mention the model licenses and that MMS output must not be published.

### Phase B: target-machine verification (human runs commands; agent prepares them and reads the results)

**G1 - Environment and preflight** [T13, T02] Run `./setup_offline.sh`, then `venv-offline/bin/python -c "import sys; sys.path.insert(0, 'scripts'); import gpu; gpu.assert_free_vram(20)"`.
Pass: models load with `HF_HUB_OFFLINE=1`; `pip check` is clean (or the venv split is documented).

**G2 - TTS bake-off** [G1, T14] Run `bench_tts.py`. **Gate H2 (human):** a native Marathi listener rates pronunciation, naturalness,
number/English-word handling and male/female voices; the agent records the primary/fallback choice, real speaker names, the
chosen `speech_speed`, and the calibrated `qa` band in `settings.json`. Also verify licenses (**Gate H1**) and set `commercial_ok`
in the lock file. Pass: one engine/voice pair approved for each gender needed.

**G3 - Image bench** [G1, T14] Run `bench_images.py`. **Gate H3 (human):** judge the look; the agent records the chosen
quantization/offload in `settings.json`. Pass: a 1344x768 image in <= 24 GB VRAM and without host OOM; seconds per image recorded.

**G4 - Ken Burns check** [T05] Render 30 s then 5 min from real scenes: `venv-offline/bin/python scripts/render_offline.py ...`. Check by eye for
jitter, then `ffprobe` duration vs audio (within one frame at 30 fps). If `zoompan` shimmers or the render time exceeds
~0.5x real time for 480p with `workers` set to the machine's cores, raise `upscale_factor` or move to `h264_nvenc`; if still
bad, write up the OpenCV frame-pipe alternative (do **not** implement it without asking).

**G5 - End-to-end on the shortest existing video** [T12, G2, G3, G4]
`./run_pipeline_offline.sh "https://www.youtube.com/watch?v=iIVpAQa2lu4"` (577 s). Pass: job `completed`;
`landscape.mp4` duration within 0.25 s of narration; portrait parts verified; `verify_video.py` passes; scene count matches
`seconds_per_image`; online outputs for the same video are untouched; no network traffic from TTS/image stages
(run once with the network disabled after the downloads).

**G6 - Upload dry run** [G5] `venv-offline/bin/python scripts/upload_youtube.py --video-id iIVpAQa2lu4-offline --dry-run`.

**G7 - Resume and invalidation** [G5] Kill the run during `tts`, restart (resumes); edit `seconds_per_image` (only prompts
onward re-run); delete one scene PNG (only that scene regenerates).

## 6. Dependency graph / suggested order

```
T01 -> T02, T03, T04, T06 (parallel)      T11 (parallel, independent)    T13 (parallel, independent)
T03 -> T09                                T02 -> T07, T10
T03 + T04 -> T05                          T06 + T07 -> T08
T14 needs T07 + T10                       T12 needs T01 T02 T03 T05 T08 T09 T10 T11
T15 needs T12 + T13                       Phase B follows Phase A (G1 .. G7)
```

## 7. Definition of done

- `venv/bin/python -m unittest discover -s tests` passes (existing and new tests, no GPU).
- `git diff` against the starting commit touches existing files only as listed in section 3, and the online flow still
  runs (`./run_pipeline.sh` behaviour unchanged; `data/jobs/<video_id>.json` format unchanged).
- G5 passes on the target machine; G6 dry run passes.
- Lock file has licenses verified (H1) for every model used in a published video.

## 8. Risks to watch (record outcomes in the README)

- **Marathi TTS quality** (pronunciation, numbers, English words, voice drift) - resolved only by gate H2.
- **Licenses** - Indic Parler-TTS and IndicF5 (and the reference voice for IndicF5) must be confirmed by a human; MMS is non-commercial;
  FLUX.1-dev, SD3.5 are not used by default.
- **Dependency conflicts** (`parler-tts` pins) - resolved in T13/G1 or by the separate `venv-tts`.
- **RAM at FLUX load** on 32 GB - the reason NF4 is the default; confirm in G3.
- **Render time** on long videos - measured in G4/G5.
- **Gemini availability** - translation, refinement, bible and prompts still need internet and a Gemini key; the run fails clearly
  if the key is missing. Download is online too.
- **Disk**: ~50-60 GB for models plus a few GB per video of scene PNGs and cached clips.

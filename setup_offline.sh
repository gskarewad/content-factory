#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [[ -f "$ROOT/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "$ROOT/.env"
    set +a
fi

if command -v python3.10 >/dev/null 2>&1; then
    PYTHON_SYS="$(command -v python3.10)"
else
    echo "ERROR: Python 3.10 is required for the pinned Parler-TTS environment." >&2
    exit 1
fi
if ! command -v nvidia-smi >/dev/null 2>&1; then
    echo "ERROR: NVIDIA driver and nvidia-smi are required." >&2
    exit 1
fi
PROFILE="$(PYTHONPATH="$ROOT/scripts" "$PYTHON_SYS" -c \
    'from common import load_settings; from offline_config import load_offline; print(load_offline(load_settings())["gpu"]["profile"])')"
VRAM_MIB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -n 1 | tr -d ' ')"
MIN_VRAM_MIB=22000
if [[ "$PROFILE" == "t4" ]]; then
    MIN_VRAM_MIB=14000
fi
if [[ ! "$VRAM_MIB" =~ ^[0-9]+$ ]] || (( VRAM_MIB < MIN_VRAM_MIB )); then
    echo "ERROR: GPU profile '$PROFILE' needs at least ${MIN_VRAM_MIB} MiB total VRAM; detected ${VRAM_MIB} MiB." >&2
    exit 1
fi
echo "GPU profile: $PROFILE; detected VRAM: ${VRAM_MIB} MiB."
echo "Using PyTorch 2.5.1 CUDA 12.4 wheels; ensure the installed NVIDIA driver supports CUDA 12.4."
for ENV_DIR in venv-offline venv-tts; do
    if [[ ! -x "$ROOT/$ENV_DIR/bin/python" || ! -x "$ROOT/$ENV_DIR/bin/pip" ]]; then
        if [[ -d "$ROOT/$ENV_DIR" ]]; then
            rm -rf "$ROOT/$ENV_DIR"
        fi
        "$PYTHON_SYS" -m venv "$ROOT/$ENV_DIR"
    fi
done

"$ROOT/venv-offline/bin/python" -m pip install -r config/requirements-lock.txt
"$ROOT/venv-offline/bin/python" -m pip install -r config/requirements-offline.txt
"$ROOT/venv-tts/bin/python" -m pip install -r config/requirements-offline-tts.txt
for ENV_DIR in venv-offline venv-tts; do
    "$ROOT/$ENV_DIR/bin/python" -m pip install --upgrade --force-reinstall \
        torch==2.5.1 torchaudio==2.5.1 --index-url https://download.pytorch.org/whl/cu124
done
"$ROOT/venv-offline/bin/python" -m pip check
"$ROOT/venv-tts/bin/python" -m pip check

mkdir -p models/tts models/image models/faster-whisper
echo "Downloading pinned models. The configured HF_TOKEN must be exported if access is gated."
env -u HF_HUB_OFFLINE -u TRANSFORMERS_OFFLINE "$ROOT/venv-offline/bin/python" - <<'PY'
import json
from pathlib import Path
from huggingface_hub import snapshot_download

root = Path.cwd()
lock = json.loads((root / "config/offline-models.lock.json").read_text())
models = {item["kind"]: item for item in lock["models"]}
snapshot_download(models["tts"]["id"], revision=models["tts"]["revision"], cache_dir=root / "models/tts")
snapshot_download(
    models["image"]["id"], revision=models["image"]["revision"], cache_dir=root / "models/image",
    allow_patterns=["model_index.json", "scheduler/*", "tokenizer/*", "tokenizer_2/*", "text_encoder/*",
                    "text_encoder_2/*", "transformer/*", "vae/*"],
    ignore_patterns=["*.bin", "*.msgpack", "*.onnx", "*.h5"],
)
settings = json.loads((root / "config/settings.json").read_text())
whisper = settings.get("transcription", {}).get("model", "small")
if "/" not in whisper and not Path(whisper).exists():
    whisper = f"Systran/faster-whisper-{whisper}"
if not Path(whisper).exists():
    snapshot_download(whisper, cache_dir=root / "models/faster-whisper")
PY

echo "Caching the description tokenizer required by the Parler model."
env -u HF_HUB_OFFLINE -u TRANSFORMERS_OFFLINE "$ROOT/venv-tts/bin/python" - <<'PY'
from pathlib import Path
from parler_tts import ParlerTTSConfig
from transformers import AutoTokenizer

cache = str(Path.cwd() / "models/tts")
revision = "660bc53c64ae83150613264111708a0465211237"
config = ParlerTTSConfig.from_pretrained("ai4bharat/indic-parler-tts", revision=revision, cache_dir=cache,
                                         local_files_only=True)
AutoTokenizer.from_pretrained(config.text_encoder._name_or_path, cache_dir=cache)
PY
echo "Checking cached model configuration with HF offline mode."
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 "$ROOT/venv-tts/bin/python" - <<'PY'
from pathlib import Path
from parler_tts import ParlerTTSConfig
from transformers import AutoTokenizer

cache = str(Path.cwd() / "models/tts")
model = "ai4bharat/indic-parler-tts"
revision = "660bc53c64ae83150613264111708a0465211237"
config = ParlerTTSConfig.from_pretrained(model, revision=revision, cache_dir=cache, local_files_only=True)
AutoTokenizer.from_pretrained(model, revision=revision, cache_dir=cache, local_files_only=True)
AutoTokenizer.from_pretrained(config.text_encoder._name_or_path, cache_dir=cache, local_files_only=True)
print("TTS tokenizer cache verified.")
PY
echo "Setup finished. Model inference and licenses still require target-machine verification."

import argparse
import json
from pathlib import Path
from faster_whisper import WhisperModel

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "models" / "faster-whisper"
SETTINGS_FILE = ROOT / "config" / "settings.json"


def load_transcription_config() -> dict:
    if not SETTINGS_FILE.is_file():
        return {}
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8")).get("transcription", {})


def transcribe(audio_path, output_dir=None):
    audio_path = Path(audio_path).expanduser().resolve()

    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    cfg = load_transcription_config()
    model = WhisperModel(
        cfg.get("model", "small"),
        device=cfg.get("device", "cpu"),
        compute_type=cfg.get("compute_type", "int8"),
        download_root=str(MODEL_DIR)
    )

    segments, info = model.transcribe(
        str(audio_path),
        language=None,
        beam_size=5,
        vad_filter=True
    )

    transcript = " ".join(
        segment.text.strip() for segment in segments
    ).strip()

    output_dir = Path(output_dir).expanduser().resolve() if output_dir else ROOT / "data" / "transcripts"
    output_dir.mkdir(parents=True, exist_ok=True)

    stem = audio_path.stem
    txt_path = output_dir / f"{stem}.txt"
    json_path = output_dir / f"{stem}.json"

    txt_path.write_text(transcript, encoding="utf-8")

    data = {
        "source_file": str(audio_path),
        "language": info.language,
        "language_probability": info.language_probability,
        "transcript": transcript
    }

    json_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print(f"Detected language: {info.language}")
    print(f"Language probability: {info.language_probability:.3f}")
    print(f"Transcript characters: {len(transcript)}")
    print(f"TXT: {txt_path}")
    print(f"JSON: {json_path}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", help="Path to input audio file")
    parser.add_argument("--output-dir", help="Directory for transcript files")
    args = parser.parse_args()

    transcribe(args.audio, args.output_dir)

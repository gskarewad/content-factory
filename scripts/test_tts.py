import os
import base64
import wave
from pathlib import Path
from dotenv import load_dotenv
from google import genai

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

client = genai.Client(
    api_key=os.environ["GEMINI_API_KEY"],
    http_options={"api_version": "v1beta"}
)

text = """
एका छोट्याशा गावात एक मुलगा राहत होता.
त्याच्या आयुष्यात अनेक अडचणी होत्या, पण त्याने कधीही हार मानली नाही.
एक दिवस त्याने असं काही केलं, ज्यामुळे संपूर्ण गावाचं आयुष्य बदलून गेलं.
"""

print("Generating Marathi speech...")

response = client.interactions.create(
    model="gemini-3.8-flash-tts",
    input=[{
        "type": "user_input",
        "content": [{
            "type": "text",
            "text": text,
            "annotations": [{
                "type": "speech_metadata",
                "style": "Natural Marathi storytelling, warm expressive female narrator, clear pronunciation, moderate pace, emotionally engaging."
            }]
        }]
    }],
    response_format={"type": "audio"},
    generation_config={
        "speech_config": [{"voice": "Kore"}]
    }
)

if not response.output_audio or not response.output_audio.data:
    raise RuntimeError("No audio returned by Gemini")

output = ROOT / "output" / "tts-test" / "marathi-kore-test.wav"
output.parent.mkdir(parents=True, exist_ok=True)

with open(output, "wb") as f:
    f.write(base64.b64decode(response.output_audio.data))

with wave.open(str(output), "rb") as audio:
    duration = audio.getnframes() / audio.getframerate()
    print("Duration:", round(duration, 2), "seconds")
    print("Sample rate:", audio.getframerate(), "Hz")

print("Saved:", output)

import math
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from voice_select import estimate_median_f0, pick_gender


class VoiceSelectTest(unittest.TestCase):
    def test_pitch_and_silence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audio.wav"
            for frequency, expected in ((120, "male"), (220, "female"), (0, "unknown")):
                samples = [
                    int(8000 * math.sin(2 * math.pi * frequency * i / 16000))
                    for i in range(16000)
                ]
                with wave.open(str(path), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    wav.writeframes(struct.pack(f"<{len(samples)}h", *samples))
                self.assertEqual(pick_gender(estimate_median_f0(path)), expected)


if __name__ == "__main__":
    unittest.main()

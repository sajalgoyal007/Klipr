"""Real local FFmpeg integration probe, without cloud calls or production writes."""
import math
import sys
import tempfile
import wave
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from config import CFG
from media import probe_media
from v2_audio import build_audio_mix
from v2_renderer import render_v2_video


def main():
    with tempfile.TemporaryDirectory(prefix="klipr_render_probe_") as folder:
        root = Path(folder)
        voice = root / "vo.wav"
        with wave.open(str(voice), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(24000)
            stream.writeframes(array("h", (int(2500 * math.sin(i * 2 * math.pi * 220 / 24000))
                                          for i in range(24000 * 12))).tobytes())
        words = [{"word": "परीक्षण", "start": i * .5, "end": i * .5 + .45} for i in range(24)]
        mixed = build_audio_mix(voice, words, [], root / "audio", CFG)
        images = []
        for i in range(6):
            image = root / f"image_{i}.png"
            with Image.new("RGB", (864, 1536), (50 + i * 20, 80, 120)) as plate:
                plate.save(image)
            images.append(image)
        shots = [{"text": "परीक्षण परीक्षण परीक्षण परीक्षण"} for _ in range(6)]
        result = render_v2_video(shots, images, words, mixed, root / "out.mp4", CFG)
        media = probe_media(result["path"], CFG)
        assert result["clips"] == 12
        assert media["has_audio"] and media["has_video"]
        assert (media["width"], media["height"]) == (720, 1280)
        print(f"PASS: real FFmpeg mix + 12 clips + ASS burn; {result['duration']}s; {result['size']} bytes")


if __name__ == "__main__":
    main()

"""Regression tests for the V2 2-second retention hook and pacing contract."""
from __future__ import annotations

import math
import shutil
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import llm
import v2_audio
import v2_renderer
from config import CFG
from media import probe_duration

_FACT_PACKET = {
    "topic": "सैटेलाइट टेस्ट",
    "claims": [{
        "fact_id": "c1",
        "statement": "सैटेलाइट का टेस्ट हुआ सिग्नल में दिक्कत पता चला 1981",
        "allowed_quantities": ["1981"],
    }],
    "allowed_quantities": ["1981"],
}

_SCENE_TEXTS = [
    "सैटेलाइट का टेस्ट हुआ सिग्नल में बड़ी दिक्कत आई",
    "मैदान में टीम पहुंची रुकावट का हल खोजा",
    "लकड़ी की गाड़ी लाए चुंबकीय असर न हो",
    "टेस्ट साफ चला सिग्नल मिला टीम को राहत",
    "असल वजह समझ आई गलत जगह थी पकड़",
    "जुगाड़ से रास्ता साफ हुआ सच ये है हाँ या ना?",
]


def _package(**overrides):
    pkg = {
        "title": "टेस्ट #Shorts",
        "hook_headline": "सिग्नल में दिक्कत!",
        "script": " ".join(_SCENE_TEXTS),
        "scenes": [{
            "text": text,
            "visual_prompt": "cinematic field test at sunrise, real engineers",
            "claim_ids": ["c1"],
            "motion": "punch_in",
            "sfx_cue": "boom",
        } for text in _SCENE_TEXTS],
    }
    pkg.update(overrides)
    return pkg


class RetentionHookTests(unittest.TestCase):
    def test_writer_19_to_24_second_constraint_and_binary_hook(self):
        self.assertEqual((llm.V2_TARGET_DURATION_MIN, llm.V2_TARGET_DURATION_MAX), (19, 24))
        self.assertEqual((llm.V2_TARGET_WORD_MIN, llm.V2_TARGET_WORD_MAX), (48, 60))
        self.assertEqual((llm.V2_HARD_WORD_MIN, llm.V2_HARD_WORD_MAX), (46, 62))
        self.assertEqual((llm.V2_HOOK_LINE_MIN_WORDS, llm.V2_HOOK_LINE_MAX_WORDS), (7, 11))
        self.assertIn("19–24 seconds", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("48–60", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("7–11 punchy", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("zero location preamble", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("hook_headline", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("FRAME 0 CORE ANOMALY BIAS", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("19–24s", llm._v2_writer_prompt({"title": "Test"}, _FACT_PACKET, "documented", None, None))
        self.assertIn("48–60", llm._V2_WORD_REPAIR_SYSTEM_PROMPT)
        self.assertIn("~54", llm._V2_WORD_REPAIR_SYSTEM_PROMPT)
        self.assertEqual(llm.v2_hard_failures(_package(), _FACT_PACKET), [])

        long_pkg = _package(script=" ".join(_SCENE_TEXTS + ["सैटेलाइट का टेस्ट"] * 6))
        failures = " | ".join(llm.v2_hard_failures(long_pkg, _FACT_PACKET))
        self.assertIn("spoken Devanagari word count", failures)
        self.assertIn("46-62", failures)

    def test_hook_headline_grounding_and_length_sanitization(self):
        # Grounded 3-5 word badge survives verbatim (with clean punctuation).
        self.assertEqual(
            llm.sanitize_hook_headline("सिग्नल में दिक्कत", _FACT_PACKET),
            "सिग्नल में दिक्कत!",
        )
        # Un-grounded words are dropped; wholly invented headlines return "".
        self.assertEqual(
            llm.sanitize_hook_headline("काल्पनिक रहस्यमयी कहानी", _FACT_PACKET),
            "",
        )
        # Unsupported numbers are never allowed in a badge.
        self.assertNotIn(
            "1900",
            llm.sanitize_hook_headline("सिग्नल में दिक्कत 1900", _FACT_PACKET),
        )
        # >5 grounded words are capped at 5.
        long_badge = llm.sanitize_hook_headline(
            "सैटेलाइट का टेस्ट हुआ सिग्नल में दिक्कत पता चला", _FACT_PACKET
        )
        self.assertEqual(len(long_badge.rstrip("!").split()), 5)
        self.assertLessEqual(len(long_badge), llm.V2_HEADLINE_MAX_CHARS + 1)
        # Latin/English is rejected.
        self.assertEqual(llm.sanitize_hook_headline("Apple सिग्नल दिक्कत", _FACT_PACKET), "")

        for headline in ("", "सिग्नल", "काल्पनिक रहस्यमयी कहानी!"):
            with self.subTest(headline=headline):
                joined = " | ".join(llm.v2_hard_failures(_package(hook_headline=headline), _FACT_PACKET))
                self.assertIn("hook_headline must be", joined)

    def test_binary_cta_allowed_but_open_question_rejected(self):
        self.assertEqual(llm.v2_hard_failures(_package(), _FACT_PACKET), [])
        bad_scenes = list(_SCENE_TEXTS)
        bad_scenes[-1] = "जुगाड़ से रास्ता साफ हुआ क्या सच में ऐसा था?"
        bad_pkg = _package(
            script=" ".join(bad_scenes),
            scenes=[{**s, "text": t} for s, t in zip(_package()["scenes"], bad_scenes)],
        )
        joined = " | ".join(llm.v2_hard_failures(bad_pkg, _FACT_PACKET))
        self.assertIn("unanswered question", joined)

    def test_beat_one_capped_under_two_seconds(self):
        for duration in (19.0, 21.5, 24.0, 30.0):
            with self.subTest(duration=duration):
                boundaries = [round(duration * i / 6, 3) for i in range(7)]
                durations = v2_renderer.beat_durations(boundaries)
                self.assertEqual(len(durations), 12)
                self.assertLessEqual(durations[0], 1.6)
                self.assertGreaterEqual(durations[0], 1.2)
                self.assertAlmostEqual(sum(durations), duration, delta=0.002)
                self.assertGreater(durations[1], 0.0)
                self.assertTrue(all(d > 0 for d in durations))

    def test_render_v2_video_uses_capped_first_beat(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            image = root / "plate.png"
            image.write_bytes(b"fixture")
            seen_durations = []

            def fake_render(image_path, destination, beat_filter, duration, config):
                seen_durations.append(duration)
                destination.write_bytes(b"fixture")

            def fake_finalize(*args, **kwargs):
                args[3].write_bytes(b"x" * 60_000)

            with patch.object(v2_renderer, "probe_duration", return_value=21.6), \
                 patch.object(v2_renderer, "checkpoint", return_value={}), \
                 patch.object(v2_renderer, "run_command", return_value=Mock(stdout="21.600000")), \
                 patch.object(v2_renderer, "_render_beat", side_effect=fake_render), \
                 patch.object(v2_renderer, "_concat_clips"), \
                 patch.object(v2_renderer, "_finalize", side_effect=fake_finalize):
                v2_renderer.render_v2_video(
                    [{"text": " " * 10}] * 6, [image] * 6, [],
                    root / "audio.wav", root / "out.mp4",
                    workdir=root / "scratch",
                    hook_headline="सिग्नल में दिक्कत!",
                )
            self.assertEqual(len(seen_durations), 12)
            self.assertLessEqual(seen_durations[0], 1.6)
            self.assertGreaterEqual(seen_durations[0], 1.2)
            self.assertGreater(seen_durations[1], 0)
            captions = (root / "scratch" / "captions.ass").read_text(encoding="utf-8")
            self.assertIn("HookBadge", captions)
            self.assertIn("सिग्नल में दिक्कत!", captions)

    def test_ass_hook_badge_frame_zero_upper_middle(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "captions.ass"
            v2_renderer.build_ass(
                [{"word": "सिग्नल", "start": 0.05, "end": 0.5}],
                path,
                hook_headline="सिग्नल में दिक्कत!",
            )
            text = path.read_text(encoding="utf-8")
        self.assertIn("Style: HookBadge,", text)
        self.assertIn("Dialogue: 1,0:00:00.00,0:00:01.80,HookBadge", text)
        self.assertIn(r"{\an5\pos(360,430)\fad(60,240)}सिग्नल में दिक्कत!", text)
        self.assertIn(r"\pos(330,800)", text)  # normal captions continue

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "captions.ass"
            v2_renderer.build_ass([], path, hook_headline="{\\pos(0,0)} एक दो तीन चार पाँच")
            self.assertNotIn(r"{\pos(0,0)}", path.read_text(encoding="utf-8"))

    def test_hook_cue_at_zero_is_soft(self):
        words = [{"start": 0.05, "end": 0.4, "word": "सिग्नल"},
                 {"start": 4.0, "end": 4.5, "word": "दिक्कत"}]
        events = v2_audio._cue_events([], words, 20.0)
        self.assertEqual(events[0], ("hook", 0.0))
        self.assertEqual(v2_audio._CUE_LENGTHS["hook"], 0.45)
        samples = v2_audio._event_samples("hook", v2_audio._CUE_LENGTHS["hook"])
        peak = max(abs(x) for x in samples)
        self.assertGreater(peak, 0.15)
        self.assertLess(peak, 0.65)
        self.assertLess(abs(samples[-1]), 0.02)

    def test_leading_silence_trim_tight_tail_and_hook_hit(self):
        if not shutil.which(CFG.ffmpeg_bin) or not shutil.which(CFG.ffprobe_bin):
            self.skipTest("FFmpeg and ffprobe required")
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            vo = td / "raw.wav"
            rate = 24000
            samples = array("h")
            for seconds, amplitude in ((.8, 0), (1, 9000), (.8, 0), (1, 9000), (.2, 300), (1.2, 0)):
                samples.extend(
                    int(amplitude * math.sin(2 * math.pi * 220 * i / rate))
                    for i in range(round(seconds * rate))
                )
            with wave.open(str(vo), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(rate)
                wf.writeframes(samples.tobytes())
            words = [{"start": .8, "end": 1.8, "word": "one"},
                     {"start": 2.6, "end": 3.8, "word": "two"}]
            out = v2_audio.build_audio_mix(vo, words, [], td / "mix", CFG)
            padded = td / "mix" / "vo.wav"
            expected = 0.05 + 3.0 + v2_audio.TRAILING_PAD_SECONDS
            self.assertAlmostEqual(probe_duration(padded, CFG), expected, delta=.03)
            self.assertAlmostEqual(words[0]["start"], .05, delta=.01)
            self.assertAlmostEqual(probe_duration(out, CFG), expected, delta=.03)
            with wave.open(str(padded), "rb") as wf:
                data = array("h", wf.readframes(wf.getnframes()))
            self.assertEqual(max(abs(x) for x in data[:round(.04 * rate)]), 0)
            self.assertGreater(max(abs(x) for x in data[round(.05 * rate):round(.15 * rate)]), 5000)
            self.assertEqual(max(abs(x) for x in data[-round(v2_audio.TRAILING_PAD_SECONDS * rate):]), 0)
            self.assertGreater(max(abs(x) for x in data[round(2.85 * rate):round(2.95 * rate)]), 50)

            with wave.open(str(out), "rb") as wf:
                mixed = array("h", wf.readframes(wf.getnframes()))
            # A subtle low-frequency boom/whoosh hit lands at t=0.0s without masking speech.
            self.assertGreater(max(abs(x) for x in mixed[:round(.05 * rate)]), 100)
            self.assertLess(max(abs(x) for x in mixed[:round(.05 * rate)]), 8000)


if __name__ == "__main__":
    unittest.main()

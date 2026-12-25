"""Offline dry-run assertions for the Shorts #51-#60 retention audit.

Every test here is deterministic and makes zero external LLM/TTS/image/YouTube
calls. It verifies the exact failure modes found in the production retention
audit: collapsed Whisper timings, caption chunking, tight tail trim, fallback
voice acoustics guard, 48-60 word alignment, canonical story dedup, publish
cooldown/lock, quantity-role binding, number ASS overlay and Frame 0 bias.
"""

import inspect
import math
import shutil
import sys
import tempfile
import unittest
import wave
from array import array
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import llm
import uploader
import v2_audio
import v2_renderer
import v2_visuals
from config import CFG
from media import probe_duration
from producer import Producer


_HINDI_WORDS = [
    "आसमान", "में", "एक", "अदृश्य", "सैटेलाइट", "चुपचाप", "घूम", "रहा", "था",
    "धरती", "के", "चारों", "ओर", "सिग्नल", "गिर", "गए", "थे", "इंजीनियर",
    "घबरा", "गए", "तभी", "एक", "पुराने", "एंटेना", "से", "संदेश", "मिला",
    "यह", "संदेश", "किसी", "और", "ग्रह", "से", "आया", "था", "सब", "ने",
    "सोचा", "कि", "यह", "एक", "त्रुटि", "है", "पर", "असली", "राज", "यह",
    "था", "कि", "सैटेलाइट", "अभी", "भी", "जीवित", "था", "सच", "या", "झूठ",
]


class RetentionAuditDryRunTests(unittest.TestCase):
    def test_collapsed_overlapping_whisper_timings_and_2_3_word_chunks(self):
        tokens = _HINDI_WORDS[:54]
        collapsed = [
            {"word": tok, "start": 0.0, "end": 0.0 if i < 40 else 0.01}
            for i, tok in enumerate(tokens)
        ]
        repaired = v2_audio._repair_collapsed_timings(collapsed, 20.0, raw=collapsed)
        self.assertEqual(len(repaired), len(tokens))
        self.assertEqual(v2_renderer.validate_word_timings(repaired, 20.0), [])
        self.assertGreater(repaired[-1]["end"], 10.0)

        chunks = v2_renderer._chunks(repaired)
        self.assertTrue(chunks)
        self.assertTrue(all(2 <= len(chunk) <= 3 for chunk in chunks))
        self.assertEqual(
            sum(len(chunk) for chunk in chunks),
            len([w for w in repaired if str(w.get("word") or "").strip()]),
        )

        # Full alignment cascade with mocked Groq Whisper returning collapsed spans.
        audio = Path("dummy_vo.wav")
        with patch.object(v2_audio, "probe_duration", return_value=20.0), \
             patch.object(v2_audio, "_groq_words", return_value=(collapsed, "groq_words", "")):
            words, mode = v2_audio.align_words_v2_detailed(audio, " ".join(tokens), CFG)
        self.assertEqual(mode, "groq_words_aligned")
        self.assertEqual(len(words), len(tokens))
        self.assertEqual(v2_renderer.validate_word_timings(words, 20.0), [])
        self.assertTrue(all(2 <= len(c) <= 3 for c in v2_renderer._chunks(words)))

    def test_tight_tail_trim_and_fallback_voice_guard(self):
        source = inspect.getsource(v2_audio._prepare_padded_voice)
        self.assertLessEqual(v2_audio.TRAILING_PAD_SECONDS, 0.1)
        self.assertIn("-45dB", source)
        self.assertIn("apad=pad_dur={TRAILING_PAD_SECONDS:.3f}", source)
        self.assertEqual((v2_audio._VOICE_F0_MIN_HZ, v2_audio._VOICE_F0_MAX_HZ), (200.0, 310.0))
        self.assertEqual((v2_audio._VOICE_RMS_MIN_DBFS, v2_audio._VOICE_RMS_MAX_DBFS), (-19.0, -10.0))

        if shutil.which(CFG.ffmpeg_bin) and shutil.which(CFG.ffprobe_bin):
            with tempfile.TemporaryDirectory() as td:
                td = Path(td)
                raw = td / "raw.wav"
                rate = 24000
                samples = array("h")
                for seconds, amplitude in ((0.5, 0), (2.0, 6000), (1.0, 0)):
                    samples.extend(
                        int(amplitude * math.sin(2 * math.pi * 240 * i / rate))
                        for i in range(round(seconds * rate))
                    )
                with wave.open(str(raw), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(rate)
                    wf.writeframes(samples.tobytes())
                words = [{"word": "सैटेलाइट", "start": 0.5, "end": 2.5}]
                padded, dur = v2_audio._prepare_padded_voice(raw, td / "mix", CFG, words)
                self.assertLess(dur, 2.8)  # old 0.45s pad + dead air is gone
                self.assertGreater(dur, 2.0)
                self.assertAlmostEqual(words[0]["start"], 0.05, delta=0.01)
                acoustics = v2_audio._voice_acoustics(padded, CFG)
                self.assertIsNotNone(acoustics["f0_hz"])
                self.assertGreater(acoustics["f0_hz"], 200.0)
                self.assertLess(acoustics["f0_hz"], 310.0)
                self.assertGreater(acoustics["rms_dbfs"], -19.0)
                self.assertLess(acoustics["rms_dbfs"], -10.0)

        # Warning-only guard: drift and silent edge-tts fallback never hard-fail.
        stats = {}
        with patch.object(
            v2_audio, "_voice_acoustics",
            return_value={"rms_dbfs": -19.3, "f0_hz": 134.0},
        ):
            result = v2_audio._log_voice_runtime(
                {
                    "path": str(Path("dummy.wav")),
                    "engine": "edge-tts",
                    "model": v2_audio.EDGE_VOICE,
                    "voice": v2_audio.EDGE_VOICE,
                    "cache_hit": False,
                    "tts_requests": 1,
                    "boundaries": [],
                },
                CFG,
                stats=stats,
            )
        self.assertIn("tts_fallback:edge-tts", result["voice_warnings"])
        self.assertIn("voice_pitch_out_of_bounds:134.0Hz", result["voice_warnings"])
        self.assertIn("voice_loudness_out_of_bounds:-19.3dBFS", result["voice_warnings"])
        self.assertEqual(stats["voice_warnings"], result["voice_warnings"])

        with patch.object(
            v2_audio, "_voice_acoustics",
            return_value={"rms_dbfs": -14.0, "f0_hz": 245.0},
        ):
            clean = v2_audio._log_voice_runtime(
                {
                    "path": str(Path("dummy.wav")),
                    "engine": "gemini",
                    "model": "gemini-2.5-flash-preview-tts",
                    "voice": "Kore",
                    "cache_hit": True,
                    "tts_requests": 0,
                    "boundaries": [],
                },
                CFG,
            )
        self.assertEqual(clean["voice_warnings"], [])

    def test_48_to_60_word_alignment_and_scene_boundaries(self):
        tokens = _HINDI_WORDS[:54]
        self.assertTrue(llm.V2_TARGET_WORD_MIN <= len(tokens) <= llm.V2_TARGET_WORD_MAX)
        words = v2_audio._proportional_words(tokens, 0.05, 20.0, 20.0)
        self.assertEqual(len(words), 54)
        self.assertEqual(v2_renderer.validate_word_timings(words, 20.0), [])
        boundaries = [0.0]
        for index in range(1, 6):
            offset = index * 9
            proportional = index * 20.0 / 6
            low = boundaries[-1] + v2_renderer.MIN_SCENE_SECONDS
            high = 20.0 - (6 - index) * v2_renderer.MIN_SCENE_SECONDS
            candidate = float(words[offset]["start"])
            boundaries.append(max(low, min(candidate, high)) if low <= high else proportional)
        boundaries.append(20.0)
        self.assertEqual(v2_renderer.validate_scene_boundaries(boundaries, words, duration=20.0), [])
        self.assertEqual(v2_renderer.beat_durations(boundaries)[0], v2_renderer.FIRST_BEAT_MAX_SECONDS)

    def test_duplicate_canonical_topic_claim_payoff_rejected_before_generation(self):
        first = {
            "title": "कुलधारा",
            "canonical_topic": "कुलधारा, राजस्थान!",
            "central_claim": "गाँव के सभी घर एक रात में खाली हो गए।",
            "payoff": "सिर्फ एक पुराना खुफिया नोट मिला।",
            "script": "गाँव के सभी घर खाली हो गए। सिर्फ एक पुराना नोट मिला।",
        }
        # Equivalent normalized triple with extra whitespace/matra/punctuation variants.
        second = {
            "title": "कुलधारा",
            "canonical_topic": "  कुलधारा  राजस्थान ",
            "central_claim": "गाँव के सभी घर एक रात में खाली हो गए",
            "payoff": "सिर्फ एक पुराना खुफिया नोट मिला",
            "script": "कुछ और बिल्कुल अलग कहानी।",
        }
        self.assertEqual(db._story_identity_key(first), db._story_identity_key(second))
        self.assertEqual(db._fingerprint(first)["story_key"], db._fingerprint(second)["story_key"])
        self.assertTrue(db._topics_collide(db._fingerprint(first), db._fingerprint(second)))
        different = {
            "title": "धोलावीरा",
            "canonical_topic": "धोलावीरा, गुजरात",
            "central_claim": "प्राचीन बंदरगाह में ज्वार की नहरें मिलीं।",
            "payoff": "असली कारण आज भी अज्ञात है।",
            "script": "यह एक बिल्कुल अलग कहानी है।",
        }
        self.assertNotEqual(db._story_identity_key(first), db._story_identity_key(different))
        self.assertFalse(db._topics_collide(db._fingerprint(first), db._fingerprint(different)))

        idea = {
            "id": 999,
            "title": "कुलधारा",
            "status": "queued",
            "source_type": "story_bank",
            "source_video_id": "kuldhara-new",
            "canonical_topic": second["canonical_topic"],
            "central_claim": second["central_claim"],
            "payoff": second["payoff"],
        }
        db_mock = Mock()
        db_mock.get_idea.return_value = idea
        db_mock.get_channels.return_value = []
        db_mock.get_settings.return_value = {}
        db_mock.is_posted_topic.return_value = {"id": 752, "title": "कुलधारा"}
        producer = Producer(db=db_mock, config=replace(CFG))
        producer.brain = Mock(context_for=Mock(return_value={}))
        with patch.object(producer, "_run_v2") as run_v2, \
             patch.object(producer.db, "claim_idea") as claim_idea:
            self.assertIsNone(producer.run(999))
        run_v2.assert_not_called()
        claim_idea.assert_not_called()
        db_mock.skip_idea.assert_called_once_with(999, "Duplicate posted story")

    def test_publish_cooldown_and_cross_process_lock(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = replace(CFG, temp_dir=Path(td))
            lock_file = Path(td) / "publish_locks" / "youtube_publish.lock"
            db_mock = Mock()
            db_mock.get_settings.return_value = {
                "auto_publish": True,
                "v2_auto_publish": True,
                "mode": "autopilot",
                "youtube_connected": True,
                "youtube_tokens": {},
            }
            table = db_mock.client.table.return_value
            table.select.return_value.gt.return_value.order.return_value.limit.return_value.execute.return_value.data = [
                {"id": 59, "published_at": "2026-12-24T00:00:00+00:00"}
            ]
            with patch.object(uploader, "_publish_draft_locked") as publish_locked:
                result = uploader.publish_draft(db_mock, {"id": 60}, allow_v2=True)
            self.assertFalse(result["published"])
            self.assertIn("publish cooldown active", result["reason"])
            publish_locked.assert_not_called()
            self.assertFalse(lock_file.exists())

            # Lock contention returns a clean skip instead of blocking forever.
            lock_file.parent.mkdir(parents=True, exist_ok=True)
            lock_file.write_text("other-process-token", encoding="utf-8")
            with patch.object(uploader.time, "sleep"), \
                 patch.object(uploader.time, "monotonic", side_effect=[0.0, 999.0]):
                with self.assertRaises(RuntimeError) as ctx:
                    with uploader._global_publish_lock(db_mock, cfg):
                        pass
            self.assertIn("global publish lock busy", str(ctx.exception))
            self.assertEqual(lock_file.read_text(encoding="utf-8"), "other-process-token")

            # Fresh lock is released on both success and failure.
            lock_file.unlink()
            table.select.return_value.gt.return_value.order.return_value.limit.return_value.execute.return_value.data = []
            with uploader._global_publish_lock(db_mock, cfg):
                self.assertTrue(lock_file.exists())
            self.assertFalse(lock_file.exists())
            self.assertGreaterEqual(uploader.PUBLISH_COOLDOWN_SECONDS, 60.0)

    def test_quantity_role_binding_mismatch(self):
        packet = {
            "allowed_quantities": ["161", "9"],
            "claims": [{"statement": "161 passengers and 9 crew were aboard"}],
            "facts": [{"statement": "161 passengers and 9 crew were aboard"}],
        }
        grounded = "161 यात्री और 9 चालक थे।"
        swapped = "9 यात्री और 161 चालक थे।"
        self.assertEqual(llm._v2_quantity_role_binding_failures(grounded, packet), [])
        self.assertEqual(llm._v2_has_unsupported_number_or_fact(grounded, packet)[0], False)
        failures = llm._v2_quantity_role_binding_failures(swapped, packet)
        self.assertTrue(any("passengers" in f and "9" in f for f in failures))
        self.assertTrue(any("crew" in f and "161" in f for f in failures))
        flagged, reasons = llm._v2_has_unsupported_number_or_fact(swapped, packet)
        self.assertTrue(flagged)
        self.assertEqual(reasons, failures)

    def test_number_math_ass_overlay_and_frame_zero_bias(self):
        packet = {
            "allowed_quantities": ["4000"],
            "claims": [{"statement": "4000 saal purana shahar"}],
            "facts": [{"statement": "4000 saal purana shahar"}],
        }
        package = {
            "hook_line": "4,000 साल पुराना शहर!",
            "script": "4,000 साल पुराना शहर में जहाज आते थे।",
        }
        overlay = llm._v2_number_math_overlay(package, packet)
        self.assertEqual(overlay, "4000")
        self.assertEqual(llm._v2_number_math_overlay({"script": "कोई संख्या नहीं"}, packet), "")

        words = v2_audio._proportional_words(["4,000", "साल", "पुराना", "शहर"], 0.0, 2.0, 2.0)
        with tempfile.TemporaryDirectory() as td:
            ass = v2_renderer.build_ass(words, Path(td) / "captions.ass", CFG, number_overlay=overlay)
            content = ass.read_text(encoding="utf-8")
            self.assertIn("Style: NumberPlate,", content)
            self.assertIn("\\t(0,220,\\fscx100\\fscy100)", content)
            self.assertIn("4000", content)
        with tempfile.TemporaryDirectory() as td:
            plain = v2_renderer.build_ass(words, Path(td) / "plain.ass", CFG)
            self.assertNotIn("NumberPlate", plain.read_text(encoding="utf-8"))

        self.assertIn("FRAME 0 CORE ANOMALY BIAS", llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn("core puzzle", v2_visuals._HOOK_FRAME0)
        shot = {"visual_prompt": "ancient stone harbour with wooden boats"}
        first = v2_visuals._shot_prompt(shot, 0, "cinematic Indian mystery")
        second = v2_visuals._shot_prompt(shot, 1, "cinematic Indian mystery")
        self.assertIn(v2_visuals._HOOK_FRAME0.strip(), first)
        self.assertNotIn(v2_visuals._HOOK_FRAME0.strip(), second)


if __name__ == "__main__":
    unittest.main()

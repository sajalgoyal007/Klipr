"""Offline tests for V2 curated relaxation, LLM failover and TTS diagnostics."""
from __future__ import annotations

import base64
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm
import producer
import v2_audio
import v2_renderer
from config import CFG
from tests.test_v2_overnight_fixes import _SCENE_TEXTS, _valid_package


def _curated_packet() -> dict:
    return {
        "curated_three_fact": True,
        "topic": "PSLV-C37 Launched 104 Satellites in One Go",
        "allowed_quantities": ["15", "2017", "104"],
        "facts": [
            {"fact_id": "c1", "statement": "PSLV-C37 launched 104 satellites.", "allowed_quantities": ["104"]},
            {"fact_id": "c1", "statement": "The launch happened on 15 February 2017.", "allowed_quantities": ["15", "2017"]},
            {"fact_id": "c1", "statement": "It set a single-launch record."},
        ],
    }


def _review(scores: dict, *, unsupported: bool = False, hard_failures: list[str] | None = None) -> dict:
    return {
        **scores,
        "has_unsupported_number_or_fact": unsupported,
        "reason": "Cleanly grounded Hindi script.",
        "hard_failures": hard_failures or [],
    }


class _Resp:
    def __init__(self, status: int, body: dict | None = None) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._body = body or {}

    def json(self) -> dict:
        return self._body


class V2RelaxationFailoverTests(unittest.TestCase):
    def test_banned_upagrah_literal_removed_but_specific_phrase_kept(self):
        self.assertNotIn("उपग्रह", llm._V2_BANNED_NEWSREADER_PHRASES)
        self.assertIn("प्रायोगिक संचार उपग्रह", llm._V2_BANNED_NEWSREADER_PHRASES)
        ban_line = next(
            line for line in llm.V2_WRITER_SYSTEM_PROMPT.splitlines()
            if "BANNED stiff/newsreader" in line
        )
        self.assertNotIn('"उपग्रह"', ban_line)
        self.assertIn('"प्रायोगिक संचार उपग्रह"', ban_line)

    def test_number_plate_preserves_single_middot_separator(self):
        self.assertEqual(v2_renderer._clean_number_overlay("104 · 2017"), "104 · 2017")
        self.assertEqual(v2_renderer._clean_number_overlay("104 • 2017"), "104 · 2017")
        self.assertEqual(v2_renderer._clean_number_overlay("104 · · · 2017"), "104 · 2017")
        self.assertEqual(v2_renderer._clean_number_overlay("182 मीटर"), "182 मीटर")

    def test_llm_failover_chain_and_env_gating(self):
        cfg = replace(
            CFG,
            gemini_api_key="g", groq_api_key="q",
            cerebras_api_key="c", openrouter_api_key="",
        )
        with patch.object(
            llm, "_gemini_native_json", side_effect=RuntimeError("Gemini V2 writer returned HTTP 429")
        ), patch.object(
            llm, "_groq_v2_chat",
            side_effect=llm._GroqUnavailable("Groq returned HTTP 429", status=429),
        ), patch.object(
            llm, "_openai_compatible_v2_chat", return_value={"texts": ["ठीक है"]}
        ) as optional:
            data, model = llm._v2_failover_json("system", "prompt", cfg)
        self.assertEqual(data, {"texts": ["ठीक है"]})
        self.assertEqual(model, llm.V2_CEREBRAS_MODEL)
        self.assertEqual(optional.call_args.kwargs["base_url"], llm.CEREBRAS_BASE)

        no_optional = replace(
            CFG, gemini_api_key="g", groq_api_key="q",
            cerebras_api_key="", openrouter_api_key="",
        )
        with patch.object(llm, "_gemini_native_json", side_effect=RuntimeError("HTTP 429")), \
             patch.object(llm, "_groq_v2_chat", side_effect=RuntimeError("HTTP 503")):
            with self.assertRaises(RuntimeError) as ctx:
                llm._v2_failover_json("system", "prompt", no_optional)
        self.assertIn("all configured providers failed", str(ctx.exception))

    def test_openai_compatible_wrapper_fails_over_on_429_and_empty_json(self):
        self.assertTrue(llm._v2_is_failover_error(llm._V2ProviderError("HTTP 429", status=429)))
        self.assertTrue(llm._v2_is_failover_error(llm._V2ProviderError("HTTP 502", status=502)))
        self.assertTrue(llm._v2_is_failover_error(RuntimeError("Read timed out")))
        self.assertTrue(llm._v2_is_failover_error(RuntimeError("empty JSON")))
        self.assertFalse(llm._v2_is_failover_error(RuntimeError("HTTP 401")))
        with patch.object(
            llm.requests, "post",
            side_effect=[_Resp(429), _Resp(200, {"choices": [{"message": {"content": ""}}]})],
        ):
            with self.assertRaises(llm._V2ProviderError) as ctx:
                llm._openai_compatible_v2_chat(
                    [{"role": "user", "content": "hi"}], CFG,
                    base_url=llm.OPENROUTER_BASE, api_key="k",
                    model=llm.V2_OPENROUTER_MODEL, label="openrouter",
                )
        self.assertTrue(llm._v2_is_failover_error(ctx.exception))
        with patch.object(
            llm.requests, "post",
            return_value=_Resp(200, {"choices": [{"message": {"content": '{"ok": true}'}}]}),
        ):
            data = llm._openai_compatible_v2_chat(
                [{"role": "user", "content": "hi"}], CFG,
                base_url=llm.OPENROUTER_BASE, api_key="k",
                model=llm.V2_OPENROUTER_MODEL, label="openrouter",
            )
        self.assertEqual(data, {"ok": True})

    def test_curated_three_fact_weak_conflict_is_warning_not_skip(self):
        package = _valid_package(_SCENE_TEXTS)
        packet = _curated_packet()
        weak = _review(
            {"hook": 13, "incident": 12, "factual_grounding": 22,
             "spoken_hindi_grammar": 16, "visual_potential": 8, "payoff": 9},
            hard_failures=["weak payoff, could be stronger"],
        )
        with patch.object(llm, "_groq_v2_chat", return_value=weak):
            qa = llm.score_v2_quality(package, packet, replace(CFG, groq_api_key="q"))
        self.assertEqual(qa["score"], 80)
        self.assertTrue(qa["passed"])
        self.assertTrue(producer._v2_qa_gate_passed(qa, package, packet))
        self.assertEqual(qa["hard_failures"], [])
        self.assertTrue(any("weak payoff" in w for w in qa["qa_warnings"]))

        # 68/100 with 22/25 grounding still passes curated 3-fact with a warning.
        weaker = _review(
            {"hook": 10, "incident": 10, "factual_grounding": 22,
             "spoken_hindi_grammar": 16, "visual_potential": 8, "payoff": 2},
            hard_failures=["weak conflict/payoff"],
        )
        with patch.object(llm, "_groq_v2_chat", return_value=weaker):
            qa68 = llm.score_v2_quality(package, packet, replace(CFG, groq_api_key="q"))
        self.assertEqual(qa68["score"], 68)
        self.assertTrue(qa68["passed"])
        self.assertTrue(producer._v2_qa_gate_passed(qa68, package, packet))
        self.assertTrue(any("weak conflict/payoff" in w for w in qa68["qa_warnings"]))
        stats = {}
        voice = {
            "engine": "edge-tts", "model": v2_audio.EDGE_VOICE,
            "voice_runtime": "edge-tts:hi-IN-MadhurNeural (voice=hi-IN-MadhurNeural rate=+18% pitch=-3Hz)",
            "voice_f0_note": "Measured F0=148.1 Hz. Expected F0 drift from edge-tts fallback.",
        }
        metadata = producer._v2_metadata(
            {"title": "PSLV-C37 Launched 104 Satellites in One Go"},
            package, packet, qa68, voice, "flux", stats,
        )
        self.assertTrue(metadata["curated_three_fact"])
        self.assertIn("F0=148.1 Hz", metadata["voice_f0_note"])
        self.assertIn("edge-tts", metadata["tts_runtime"])
        meta_for_publish = {
            **metadata,
            "qa_breakdown": {"factual_grounding": 22},
            "controller_checks": {k: True for k in producer._V2_CONTROLLER_CHECKS},
        }
        # 68/100 with payoff 2/15 still renders into review, but must NOT auto-publish.
        self.assertFalse(producer.v2_hard_qa_verified(meta_for_publish))

        # Grounding <20/25 and unsupported numbers/facts still hard-block.
        low_grounding = _review(
            {"hook": 12, "incident": 12, "factual_grounding": 19,
             "spoken_hindi_grammar": 16, "visual_potential": 8, "payoff": 10},
        )
        with patch.object(llm, "_groq_v2_chat", return_value=low_grounding):
            qa_low = llm.score_v2_quality(package, packet, replace(CFG, groq_api_key="q"))
        self.assertFalse(qa_low["passed"])
        self.assertFalse(producer._v2_qa_gate_passed(qa_low, package, packet))
        unsupported = _review(
            {"hook": 13, "incident": 13, "factual_grounding": 25,
             "spoken_hindi_grammar": 17, "visual_potential": 7, "payoff": 10},
            unsupported=True,
        )
        with patch.object(llm, "_groq_v2_chat", return_value=unsupported):
            qa_bad = llm.score_v2_quality(package, packet, replace(CFG, groq_api_key="q"))
        self.assertFalse(qa_bad["passed"])
        self.assertTrue(qa_bad["has_unsupported_number_or_fact"])

        # Generic (non-curated) packets keep the strict 80/75 gate.
        generic = {"allowed_quantities": ["150"], "facts": [{"fact_id": "c1", "statement": "150 metres."}]}
        with patch.object(llm, "_groq_v2_chat", return_value=weaker):
            qa_generic = llm.score_v2_quality(package, generic, replace(CFG, groq_api_key="q"))
        self.assertFalse(qa_generic["passed"])
        self.assertFalse(producer._v2_qa_gate_passed(qa_generic, package, generic))

    def test_scene6_only_vague_question_repair(self):
        scenes = list(_SCENE_TEXTS)
        scenes[5] = (
            "जुगाड़ से रास्ता साफ हुआ सच ये है। "
            "क्या आपने कभी सैटेलाइट देखे हैं?"
        )
        package = _valid_package(scenes)
        packet = _curated_packet()
        failures = llm.v2_hard_failures(package, packet)
        self.assertEqual(len(failures), 1)
        self.assertIn("final shot ends on an unanswered question", failures[0])
        repaired = llm._v2_repair_final_vague_question(package, packet)
        self.assertIsNotNone(repaired)
        assert repaired is not None
        self.assertEqual(repaired["scenes"][:5], package["scenes"][:5])
        self.assertNotIn("?", repaired["scenes"][5]["text"])
        self.assertIn("जुगाड़ से रास्ता साफ हुआ", repaired["scenes"][5]["text"])
        self.assertEqual(repaired["final_shot_repaired"], "dropped_trailing_vague_question")
        self.assertEqual(llm.v2_hard_failures(repaired, packet), [])
        self.assertEqual(repaired["script"], " ".join(s["text"] for s in repaired["scenes"]))

        # Any other hard failure must not be auto-repaired.
        other = dict(package)
        other["scenes"] = [dict(s) for s in package["scenes"]]
        other["scenes"][0]["text"] = other["scenes"][0]["text"] + " " + other["scenes"][1]["text"]
        other["script"] = " ".join(s["text"] for s in other["scenes"])
        self.assertIsNone(llm._v2_repair_final_vague_question(other, packet))

    def test_sarvam_primary_adapter_and_voice_runtime_explanation(self):
        cfg = replace(
            CFG,
            sarvam_api_key="sarvam-key", sarvam_tts_model="bulbul:v4:flash",
            sarvam_tts_speaker="abhilash", gemini_api_key="",
        )
        wav = b"RIFF" + b"\x00" * 4000 + b"WAVEfmt "
        resp = _Resp(200, {"audios": [base64.b64encode(wav).decode("ascii")]})
        written: list[Path] = []

        def fake_run_command(cmd, **kwargs):
            dest = Path(cmd[-1])
            dest.write_bytes(wav)
            written.append(dest)

        with patch.object(v2_audio.requests, "post", return_value=resp) as post, \
             patch.object(v2_audio, "run_command", side_effect=fake_run_command), \
             patch.object(v2_audio, "_voice_acoustics", return_value={"rms_dbfs": -15.0, "f0_hz": 220.0}):
            info = v2_audio._sarvam_tts("नमस्ते दुनिया।", Path("sarvam.wav"), cfg)
        self.assertEqual(info["engine"], "sarvam")
        self.assertEqual(info["model"], "bulbul:v4:flash")
        self.assertEqual(post.call_args.kwargs["headers"]["api-subscription-key"], "sarvam-key")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["inputs"], ["नमस्ते दुनिया।"])
        self.assertEqual(body["target_language_code"], "hi-IN")
        self.assertEqual(body["speaker"], "abhilash")
        self.assertTrue(written)

        # Primary Sarvam, then Gemini/Edge fallbacks remain intact.
        def fake_sarvam(_script, destination, _config):
            destination.write_bytes(wav)
            return info

        with patch.object(v2_audio, "_sarvam_tts", side_effect=fake_sarvam), \
             patch.object(v2_audio, "_voice_acoustics", return_value={"rms_dbfs": -15.0, "f0_hz": 220.0}):
            stats: dict = {}
            result = v2_audio.synthesize_v2_voice(
                "नमस्ते दुनिया।", Path("primary.wav"), cfg, stats=stats
            )
        self.assertEqual(result["engine"], "sarvam")
        self.assertEqual(stats["tts_engine"], "sarvam")
        self.assertIn("sarvam", stats["voice_runtime"])

        def fake_edge(_script, destination, _config):
            destination.write_bytes(wav)
            return {"path": destination, "engine": "edge-tts", "model": v2_audio.EDGE_VOICE, "boundaries": []}

        with patch.object(v2_audio, "_sarvam_tts", side_effect=RuntimeError("HTTP 429")), \
             patch.object(v2_audio, "_edge_fallback", side_effect=fake_edge), \
             patch.object(v2_audio, "_voice_acoustics", return_value={"rms_dbfs": -17.35, "f0_hz": 148.1}):
            stats2: dict = {}
            fallback = v2_audio.synthesize_v2_voice(
                "नमस्ते दुनिया।", Path("fallback.wav"), cfg, stats=stats2
            )
        self.assertEqual(fallback["engine"], "edge-tts")
        self.assertIn("tts_fallback:edge-tts", stats2["voice_warnings"])
        self.assertIn("voice_pitch_out_of_bounds:148.1Hz", stats2["voice_warnings"])
        self.assertIn("F0=148.1 Hz", stats2["voice_f0_note"])
        self.assertIn("hi-IN-MadhurNeural rate=+18% pitch=-3Hz", stats2["voice_f0_note"])
        self.assertIn("edge-tts:hi-IN-MadhurNeural", stats2["voice_runtime"])


if __name__ == "__main__":
    unittest.main()

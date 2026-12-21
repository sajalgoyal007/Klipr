import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_scout
import llm
import v2_renderer
from api_server import StudioService
from config import CFG
from db import _metadata_tags, _normalize_row
from v2_audio import _interaction_payload
from v2_visuals import build_flux_multipart


class V2Tests(unittest.TestCase):
    def test_denylist(self):
        for title in ("Election politics results", "President impeachment", "Section 138 court ruling",
                      "Medical diagnosis advice", "Top 5 Indian mysteries", "Top 7 secrets",
                      "Top 10 facts", "Movie explained ending", "Soap opera episode"):
            with self.subTest(title=title):
                self.assertTrue(cloud_scout.is_denied_topic(title))
        self.assertFalse(cloud_scout.is_denied_topic("ISRO APPLE bullock cart antenna test"))

    def test_story_bank_and_actual_retrieval(self):
        bank = cloud_scout.load_story_bank()
        self.assertEqual(len(bank), 12)
        self.assertEqual(bank[0]["source_url"], "https://www.isro.gov.in/APPLE.html")
        with patch.object(cloud_scout, "_get", side_effect=TimeoutError):
            packet = cloud_scout.retrieve_fact_packet({"title": "invented headline", "summary": "fake evidence",
                                                       "source_url": "https://example.com/story"})
        self.assertEqual(packet["facts"], [])

    def test_fake_stats_and_template_hard_fail(self):
        packet = {"facts": [{"fact_id": "a", "statement": "test", "allowed_quantities": []}]}
        for number in ("20%", "बीस प्रतिशत", "दस गुना"):
            package = {"script": number, "scenes": [], "fallback": True}
            failures = llm.v2_hard_failures(package, packet)
            self.assertTrue(any("unsupported quantity" in f for f in failures))
            self.assertIn("fallback scripts are prohibited", failures)

    def test_fact_ids_and_quantities_reach_writer(self):
        packet = {"facts": [{"fact_id": "apple-01", "statement": "Launched in 1981",
                              "allowed_quantities": ["1981"]}]}
        self.assertIn("apple-01", llm._v2_fact_text(packet))
        self.assertIn("apple-01", llm._v2_claim_id_set(packet))
        self.assertIn(1981, llm._v2_allowed_quantities(packet)[0])
        self.assertTrue(llm._v2_quantity_unsupported((1981, "%"), llm._v2_allowed_quantities(packet)))

    def test_bilingual_month_and_number_evidence(self):
        packet = {
            "allowed_quantities": ["19", "1981", "3"],
            "claims": [{
                "fact_id": "apple-02",
                "statement": "Launched on June 19, 1981 by the third development flight.",
                "allowed_quantities": ["19", "1981", "3"],
            }],
            "facts": [{
                "fact_id": "apple-02",
                "statement": "Launched on June 19, 1981 by the third development flight.",
                "allowed_quantities": ["19", "1981", "3"],
            }],
        }
        supported = llm._v2_has_unsupported_number_or_fact(
            "जून में तीन और उन्नीस, 1981", packet
        )[1]
        self.assertEqual(supported, [])
        invented = llm._v2_has_unsupported_number_or_fact(
            "सौ साल में 1900", packet
        )[1]
        self.assertTrue(any("सौ" in reason for reason in invented))
        self.assertTrue(any("1900" in reason for reason in invented))
        prompt = llm._v2_writer_prompt(
            {"title": "Apple"}, packet, "general", None, "word count 100"
        )
        self.assertIn("every supported", prompt)
        self.assertIn("avoid banned newsreader phrases", prompt)
        self.assertIn("BANNED stiff/newsreader phrases", llm.V2_WRITER_SYSTEM_PROMPT)

    def test_repair_prompts_include_fact_packet_and_word_target(self):
        packet = {
            "allowed_quantities": ["19", "1981", "3"],
            "claims": [{"fact_id": "apple-02", "statement": "Launched on June 19, 1981.", "allowed_quantities": ["19", "1981"]}],
            "facts": [{"fact_id": "apple-02", "statement": "Launched on June 19, 1981.", "allowed_quantities": ["19", "1981"]}],
        }
        pkg = {"scenes": [{"text": "एक दृश्य", "claim_ids": ["apple-02"]} for _ in range(6)], "script": "एक दृश्य " * 6}
        seen = {}

        def fake_gemini(system, prompt, config, **kwargs):
            seen["system"] = system
            seen["prompt"] = prompt
            return {"texts": ["एक दो तीन चार पांच छह सात आठ नौ दस ग्यारह बारह तेरह"] * 6}

        cfg = replace(CFG, gemini_api_key="x", groq_api_key="")
        with patch.object(llm, "_gemini_native_json", side_effect=fake_gemini):
            fixed = llm._v2_repair_texts(pkg, cfg, "fix hook", packet)
            self.assertIn("ALLOWED QUANTITIES", seen["prompt"])
            self.assertIn("19", seen["prompt"])
            self.assertIn("1981", seen["prompt"])
            self.assertIn("68-84", seen["prompt"])
            self.assertIn("Do NOT introduce any new number", seen["prompt"])
            self.assertEqual(len(fixed["scenes"]), 6)
            seen.clear()
            fixed2 = llm._v2_repair_word_count(pkg, cfg, "too long", packet)
            self.assertIn("ALLOWED QUANTITIES", seen["prompt"])
            self.assertIn("19", seen["prompt"])
            self.assertIn("68 and 84", seen["prompt"])
            self.assertIn("Do NOT introduce any new number", seen["prompt"])
            self.assertEqual(len(fixed2["scenes"]), 6)

    def test_unavailable_reviewer_cannot_heuristically_pass(self):
        cfg = replace(CFG, groq_api_key="")
        with patch.object(llm, "heuristic_quality", side_effect=AssertionError("heuristic called")):
            verdict = llm.score_v2_quality({}, {}, cfg)
        self.assertEqual(verdict["status"], "qa_pending")
        self.assertFalse(verdict["passed"])

    def test_multipart_and_tts_shape(self):
        files, headers = build_flux_multipart("satellite on cart")
        self.assertEqual(files["width"], (None, "864"))
        self.assertEqual(files["height"], (None, "1536"))
        self.assertNotIn("steps", files)
        self.assertNotIn("Content-Type", headers)
        payload = _interaction_payload("यह परीक्षण है।", "gemini-3.8-flash-tts", "Kore")
        content = payload["input"][0]["content"][0]
        self.assertEqual(content["text"], "यह परीक्षण है।")
        self.assertEqual(content["annotations"][0]["type"], "speech_metadata")

    def test_ass_keeps_devanagari(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "captions.ass"
            v2_renderer.build_ass([{"word": w, "start": i, "end": i + .8}
                                   for i, w in enumerate("अंतरिक्ष में उपग्रह गया".split())], path)
            text = path.read_text(encoding="utf-8")
        for expected in ("Noto Sans Devanagari", "58", "\\pos(330,800)", "अंतरिक्ष", "&H0052D5FF&", "\\k"):
            self.assertIn(expected, text)

    def test_renderer_cleanup_on_failure(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            image = root / "source.png"
            image.write_bytes(b"fixture")
            workspace = root / "scratch"
            workspace.mkdir()
            with patch.object(v2_renderer.tempfile, "mkdtemp", return_value=str(workspace)), \
                 patch.object(v2_renderer, "probe_duration", return_value=30), \
                 patch.object(v2_renderer, "_render_beat", side_effect=RuntimeError("encoder failure")):
                with self.assertRaises(RuntimeError):
                    v2_renderer.render_v2_video([{}] * 6, [image] * 6, [], root / "audio.wav", root / "out.mp4")
            self.assertFalse(workspace.exists())
            self.assertTrue(image.exists())

    def test_v2_autopilot_never_publishes_legacy_status(self):
        db = Mock()
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 8
        db.get_idea.return_value = {"id": 1, "status": "queued"}
        db.get_settings.return_value = {"mode": "autopilot", "auto_publish": True}
        draft = {"id": 2, "status": "waiting_ok", "video_mode": "cinematic",
                 "tags": ["v2:pipeline=cinematic_story"]}
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(1)
        publish.assert_not_called()
        self.assertFalse(result["publish"]["published"])

    def test_metadata_survives_old_schema(self):
        metadata = {"pipeline": "cinematic_story", "fact_packet": {"facts": [{"fact_id": "a"}]},
                    "source_urls": ["https://www.isro.gov.in/APPLE.html"], "clip_count": 12}
        restored = _normalize_row({"tags": _metadata_tags(metadata)})
        self.assertEqual(restored["metadata"]["fact_packet"], metadata["fact_packet"])
        self.assertEqual(restored["metadata"]["clip_count"], 12)

    def test_direct_publisher_blocks_before_credentials(self):
        from uploader import publish_draft
        db = Mock()
        result = publish_draft(db, {"status": "waiting_ok", "tags": ["v2:pipeline=cinematic_story"]})
        self.assertFalse(result["published"])
        db.get_settings.assert_not_called()


if __name__ == "__main__":
    unittest.main()

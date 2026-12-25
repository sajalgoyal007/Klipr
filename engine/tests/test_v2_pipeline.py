import base64
import hashlib
import io
import sys
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch, ANY

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_scout
import llm
import quota
import stage_cache
import uploader
import v2_audio
import v2_renderer
import v2_visuals
from api_server import StudioService
from config import CFG
from db import _metadata_tags, _normalize_row
from producer import Producer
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
        self.assertGreaterEqual(len(bank), 50)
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
        self.assertIn("BANNED stiff/newsreader/cliché phrases", llm.V2_WRITER_SYSTEM_PROMPT)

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
            self.assertIn("48-60", seen["prompt"])
            self.assertIn("Do NOT introduce any new number", seen["prompt"])
            self.assertEqual(len(fixed["scenes"]), 6)
            seen.clear()
            fixed2 = llm._v2_repair_word_count(pkg, cfg, "too long", packet)
            self.assertIn("ALLOWED QUANTITIES", seen["prompt"])
            self.assertIn("19", seen["prompt"])
            self.assertIn("48 and 60", seen["prompt"])
            self.assertIn("Do NOT introduce any new number", seen["prompt"])
            self.assertEqual(len(fixed2["scenes"]), 6)

    def test_unavailable_reviewer_cannot_heuristically_pass(self):
        cfg = replace(CFG, groq_api_key="")
        with patch.object(llm, "heuristic_quality", side_effect=AssertionError("heuristic called")):
            verdict = llm.score_v2_quality({}, {}, cfg)
        self.assertEqual(verdict["status"], "qa_pending")
        self.assertFalse(verdict["passed"])

    def test_subjective_ending_note_does_not_block_hard_gate_pass(self):
        scene_texts = [
            "सैटेलाइट का टेस्ट हुआ सिग्नल में बड़ी दिक्कत आई",
            "मैदान में टीम पहुंची रुकावट का हल खोजा",
            "लकड़ी की गाड़ी लाए चुंबकीय असर न हो",
            "टेस्ट साफ चला सिग्नल मिला टीम को राहत",
            "असल वजह समझ आई गलत जगह थी पकड़",
            "जुगाड़ से रास्ता साफ हुआ सच ये है हाँ या ना?",
        ]
        package = {
            "title": "टेस्ट #Shorts",
            "hook_headline": "सिग्नल में दिक्कत!",
            "script": " ".join(scene_texts),
            "scenes": [
                {"text": scene_texts[i],
                 "visual_prompt": "cinematic field test at sunrise, real engineers",
                 "claim_ids": ["c1"], "motion": "punch_in", "sfx_cue": "boom"}
                for i in range(6)
            ],
        }
        fact_packet = {"facts": [{"fact_id": "c1", "statement": "सैटेलाइट का टेस्ट हुआ सिग्नल में दिक्कत पता चला", "allowed_quantities": [], "source_url": "https://example.com"}]}
        review = {
            "hook": 13, "incident": 13, "factual_grounding": 25,
            "spoken_hindi_grammar": 18, "visual_potential": 8, "payoff": 10,
            "has_unsupported_number_or_fact": False,
            "reason": "Ending could be stronger, but facts are clean.",
            "hard_failures": ["REPAIRABLE: Make the final 3 seconds give a punchy concrete payoff."]
        }
        cfg = replace(CFG, groq_api_key="g")
        with patch.object(llm, "_groq_v2_chat", return_value=review):
            verdict = llm.score_v2_quality(package, fact_packet, cfg)
        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["status"], "passed")
        self.assertEqual(verdict["score"], 87)
        self.assertEqual(verdict["grounding"], 25)
        self.assertFalse(verdict["has_unsupported_number_or_fact"])
        self.assertEqual(verdict["hard_failures"], [])
        self.assertTrue(any("ending" in str(w).lower() or "repairable" in str(w).lower() for w in verdict.get("qa_warnings") or []))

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
                 patch.object(v2_renderer, "checkpoint", return_value={}), \
                 patch.object(v2_renderer, "_render_beat", side_effect=RuntimeError("encoder failure")):
                with self.assertRaises(RuntimeError):
                    v2_renderer.render_v2_video([{}] * 6, [image] * 6, [], root / "audio.wav", root / "out.mp4")
            self.assertFalse(workspace.exists())
            self.assertTrue(image.exists())

    def test_autopilot_holds_while_v2_auto_publish_is_false(self):
        db = Mock()
        db.get_settings.return_value = {"v2_auto_publish": False}
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer:
            result = StudioService().produce()
        self.assertEqual(result["status"], "review_hold")
        producer.assert_not_called()
        db.get_top_queued_ideas.assert_not_called()

    def test_whisper_upload_uses_normalized_audio_and_parses_segments(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            vo = root / "voice.wav"
            with wave.open(str(vo), "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(24000)
                wf.writeframes(b"\x00\x00" * 24000)
            cfg = replace(CFG, groq_api_key="g", ffmpeg_bin="ffmpeg")

            def fake_run(cmd, **kwargs):
                # create the normalized output file the code expects
                out = Path(cmd[-1])
                out.write_bytes(b"ID3" + b"\x00" * 2048)
                return ""

            captured = {}
            def fake_post(url, headers=None, files=None, timeout=None):
                # read file bytes while handle is open
                name, fh, mime = files["file"]
                captured["name"] = name
                captured["mime"] = mime
                captured["bytes"] = fh.read()
                captured["model"] = files["model"][1]
                captured["gran"] = files["timestamp_granularities[]"][1]
                captured["format"] = files["response_format"][1]
                captured["lang"] = files["language"][1]
                return type("R", (), {"status_code": 200, "text": "{}", "headers": {}, "json": lambda self: {
                    "segments": [
                        {"start": 0.0, "end": 1.2, "text": "नमस्ते दुनिया"},
                        {"start": 1.2, "end": 2.4, "text": "टेस्ट पास"},
                    ]
                }})()

            with patch.object(v2_audio, "run_command", side_effect=fake_run), \
                 patch.object(v2_audio.requests, "post", side_effect=fake_post):
                words, mode = v2_audio.align_words_v2_detailed(vo, "नमस्ते दुनिया टेस्ट पास", config=cfg)

            self.assertIn(mode, {"groq_segments", "groq_words_aligned", "groq_span_proportional"})
            self.assertEqual([w["word"] for w in words], ["नमस्ते", "दुनिया", "टेस्ट", "पास"])
            self.assertTrue(all(w["end"] > w["start"] for w in words))
            self.assertEqual(captured["name"], "voice.whisper.mp3")
            self.assertEqual(captured["mime"], "audio/mpeg")
            self.assertTrue(len(captured["bytes"]) > 0)
            self.assertEqual(captured["model"], v2_audio.GROQ_WHISPER_MODEL)
            self.assertEqual(captured["gran"], "word")
            self.assertEqual(captured["format"], "verbose_json")
            self.assertEqual(captured["lang"], "hi")

    def test_alignment_failure_surfaces_exact_reason(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            vo = root / "voice.wav"
            with wave.open(str(vo), "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(24000)
                wf.writeframes(b"\x00\x00" * 24000)
            cfg = replace(CFG, groq_api_key="g", ffmpeg_bin="ffmpeg")
            def fake_run(cmd, **kwargs):
                out = Path(cmd[-1]); out.write_bytes(b"ID3" + b"\x00" * 128); return ""
            bad = type("R", (), {"status_code": 401, "text": "{\"error\":\"bad\"}", "headers": {}, "json": lambda self: (_ for _ in ()).throw(ValueError("no json"))})()
            with patch.object(v2_audio, "run_command", side_effect=fake_run), \
                 patch.object(v2_audio.requests, "post", return_value=bad), \
                 patch.object(v2_audio, "probe_duration", return_value=1.0):
                words, mode = v2_audio.align_words_v2_detailed(vo, "?????? ???????", config=cfg)
        self.assertEqual(mode, "duration_proportional")
        self.assertEqual(len(words), 2)
        self.assertTrue(all(w["end"] > w["start"] for w in words))

    def test_runtime_failure_records_reason_not_null_skip(self):
        db = Mock()
        db.get_channels.return_value = []
        producer = Producer(db=db, config=replace(CFG))
        idea = {"id": 690, "title": "t", "status": "queued", "source_type": "story_bank", "source_video_id": "isro-apple-satellite"}
        with patch.object(producer.db, "get_idea", return_value=idea), \
             patch.object(producer.db, "claim_idea", return_value=True), \
             patch.object(producer.brain, "context_for", return_value={"duplicate": False, "top_niche": "general"}), \
             patch.object(producer, "_run_v2", side_effect=RuntimeError("Word alignment unavailable: Groq Whisper failed: HTTP 401: bad; Edge failed: no Edge WordBoundary timings captured")):
            with self.assertRaises(RuntimeError):
                producer.run(690)
        db.fail_idea.assert_called_once()
        args = db.fail_idea.call_args.args
        self.assertEqual(args[0], 690)
        self.assertIn("Word alignment unavailable", args[1])
        self.assertNotEqual(args[1], None)

    def test_v2_autopilot_never_publishes_legacy_status(self):
        db = Mock()
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 8
        db.get_idea.return_value = {"id": 1, "status": "queued"}
        db.is_posted_topic.return_value = None
        db.get_settings.return_value = {"mode": "autopilot", "auto_publish": True}
        draft = {"id": 2, "status": "waiting_ok", "video_mode": "cinematic",
                 "tags": ["v2:pipeline=cinematic_story"]}
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(1)
        publish.assert_not_called()
        self.assertFalse(result["publish"]["published"])

    def _v2_produce_fixture(self, v2_auto_publish, *, qa_ok=True):
        db = Mock()
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 3
        db.get_idea.return_value = {
            "id": 1, "status": "queued",
            "title": "Chandrayaan-3's Shiv Shakti Landing Point",
        }
        db.is_posted_topic.return_value = None
        db.get_settings.return_value = {
            "mode": "autopilot", "auto_publish": True,
            "v2_auto_publish": v2_auto_publish,
        }
        metadata = {
            "pipeline": "cinematic_story",
            "qa_score": 83 if qa_ok else 45,
            "qa_status": "passed" if qa_ok else "failed",
            "duration_seconds": 31.917,
            "video_duration": 31.916667,
            "vo_duration": 31.910083,
            "controller_checks": {
                "audio_ok": True, "captions_ok": True, "visuals_ok": True,
                "duration_ok": True, "size_ok": True,
            },
            "review_required": True,
        }
        draft = {"id": 2, "status": "review", "video_mode": "cinematic_story", "metadata": metadata}
        return db, draft

    def test_v2_review_block_honors_v2_auto_publish_false(self):
        db, draft = self._v2_produce_fixture(False)
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(1)
        publish.assert_not_called()
        self.assertFalse(result["publish"]["published"])
        self.assertEqual(result["publish"]["reason"], "v2_auto_publish=false (review mode)")

    def test_v2_publish_eligible_only_with_true_and_passed_gates(self):
        db, draft = self._v2_produce_fixture(True)
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer, \
             patch("uploader.publish_draft", return_value={"published": True, "video_id": "abc"}) as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(1)
        publish.assert_called_once_with(db, draft, allow_v2=True)
        self.assertTrue(result["publish"]["published"])
        self.assertEqual(result["draft_status"], "posted")

    def test_v2_review_block_stays_when_hard_qa_fails(self):
        db, draft = self._v2_produce_fixture(True, qa_ok=False)
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer, \
             patch("uploader.publish_draft") as publish:
            producer.return_value.run.return_value = draft
            result = StudioService().produce(1)
        publish.assert_not_called()
        self.assertEqual(result["publish"]["reason"], "v2_hard_qa_not_verified")

    def test_chandrayaan_south_pole_hook_resolves_without_network(self):
        entry = next(
            item for item in cloud_scout.load_story_bank()
            if item["id"] == "chandrayaan-3-shiv-shakti-point"
        )
        self.assertEqual(
            cloud_scout.missing_hook_terms(
                cloud_scout.hook_terms(entry, entry["title"]), entry["fact_packet"]
            ),
            [],
        )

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


    def test_apple_packet_includes_hook_facts_without_network(self):
        entry = next(
            item for item in cloud_scout.load_story_bank()
            if item["id"] == "isro-apple-bullock-cart"
        )
        with patch.object(
            cloud_scout, "_get", return_value="APPLE was built in industrial sheds. Intro only."
        ):
            packet = cloud_scout.retrieve_fact_packet(entry)
        statements = " ".join(str(f.get("statement")) for f in packet["facts"])
        for phrase in ("bullock cart", "non-magnetic", "₹150"):
            self.assertIn(phrase, statements)
        self.assertEqual(cloud_scout.missing_hook_terms(entry["hook_terms"], packet), [])

    def test_story_entry_fuzzy_match(self):
        from producer import _v2_story_entry

        entry = _v2_story_entry({
            "source_video_id": "isro-apple-bullock-cart_fresh_189284",
            "title": "ISRO's APPLE Satellite and the Bullock-Cart Test",
        })
        self.assertIsNotNone(entry)
        self.assertEqual(entry["id"], "isro-apple-bullock-cart")

    def test_evidence_gate_skips_before_writer(self):
        from producer import Producer

        db = Mock()
        producer = Producer(db=db)
        idea = {
            "id": 690,
            "title": "ISRO's APPLE Satellite and the Bullock-Cart Test",
            "source_video_id": "isro-apple-bullock-cart_fresh_189284",
            "metadata": {},
            "transcript": "",
            "status": "queued",
        }
        stale = {
            "facts": [{"fact_id": "stale-01", "statement": "APPLE was an Indian satellite."}],
            "source_excerpt": "intro only",
        }
        with patch("producer._v2_fact_packet", return_value=stale), \
             patch("producer.enrich_fact_packet", side_effect=lambda entry, packet: packet), \
             patch("producer.generate_v2_package", side_effect=AssertionError("writer called")), \
             patch("producer.checkpoint"):
            result = producer._run_v2(idea, 690, "science", {}, Path("."))
        self.assertIsNone(result)
        reason = db.skip_idea.call_args.args[1]
        self.assertIn("evidence_missing_hook_fact", reason)



    def test_story_bank_schema_and_uniqueness(self):
        bank = cloud_scout.load_story_bank()
        self.assertGreaterEqual(len(bank), 50)
        ids = [str(e.get("id") or "") for e in bank]
        self.assertEqual(len(ids), len(set(ids)))
        for e in bank:
            for key in ("id","title","category","kind","hook_angle","source_url","fact_packet"):
                self.assertTrue(e.get(key), (e.get("id"), key))
            self.assertIn(e.get("kind"), ("documented","folklore"))
            fp = e.get("fact_packet") or {}
            facts = fp.get("facts") or []
            self.assertGreaterEqual(len(facts), 3, e.get("id"))
            self.assertIsInstance(e.get("allowed_quantities"), list)
            texts = " ".join(str(f.get("statement") or "") for f in facts)
            self.assertTrue(len(texts) > 30, e.get("id"))

    def test_daily_cap_enforced_to_safe_max(self):
        from db import Database
        db = Database.__new__(Database)
        db.cfg = Mock(daily_video_limit=8)
        db.get_settings = Mock(return_value={"daily_limit": 99})
        self.assertEqual(db.daily_limit(), 3)
        db.get_settings = Mock(return_value={"daily_limit": 2})
        db.cfg = Mock(daily_video_limit=8)
        self.assertEqual(db.daily_limit(), 2)

    def test_storage_retention_filter_only_old_posted(self):
        from db import Database
        from datetime import datetime, timedelta, timezone
        db = Database.__new__(Database)
        old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        recent = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        rows = [
            {"id": 1, "status": "posted", "video_url": "https://x.supabase.co/storage/v1/object/public/klipr-renders/a.mp4", "created_at": old, "posted_at": old},
            {"id": 2, "status": "review", "video_url": "https://x.supabase.co/storage/v1/object/public/klipr-renders/b.mp4", "created_at": old, "posted_at": old},
            {"id": 3, "status": "scheduled", "video_url": "https://x.supabase.co/storage/v1/object/public/klipr-renders/c.mp4", "created_at": old, "posted_at": old},
            {"id": 4, "status": "posted", "video_url": "https://x.supabase.co/storage/v1/object/public/klipr-renders/d.mp4", "created_at": recent, "posted_at": recent},
            {"id": 5, "status": "posted", "video_url": None, "created_at": old, "posted_at": old},
        ]
        storage = Mock()
        storage.from_.return_value.remove.return_value = {}
        db.client = Mock()
        def table(name):
            t = Mock()
            t.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = rows
            t.update.return_value.eq.return_value.execute.return_value.data = [{"id":1}]
            return t
        db.client.table.side_effect = table
        db.client.storage = storage
        db.update_draft = Mock(return_value={"id":1})
        res = db.cleanup_old_render_storage(retention_days=14)
        self.assertEqual(res["deleted"], 1)
        storage.from_.return_value.remove.assert_called_once_with(["a.mp4"])
        db.update_draft.assert_called_once()

    def test_v2_hard_failures_blocks_repetition_and_logic_flip(self):
        fact_packet = {"claims":[{"fact_id":"c1","statement":"APPLE was tested in a non-magnetic setting using a wooden bullock cart."}],"allowed_quantities":[150]}
        pkg = {
            "script":"एक ही लाइन। एक ही लाइन। सैटेलाइट टेस्ट हुआ। बिना चुंबकीय असर वाले उपकरण लाए। लकड़ी की गाड़ी आई। एक सौ पचास का खर्च।",
            "scenes":[
                {"text":"एक ही लाइन।","claim_ids":["c1"],"visual_prompt":"real village road","motion":"slow_zoom_in","sfx_cue":"whoosh"},
                {"text":"एक ही लाइन।","claim_ids":["c1"],"visual_prompt":"real field","motion":"slow_zoom_out","sfx_cue":"pulse"},
                {"text":"सैटेलाइट टेस्ट हुआ।","claim_ids":["c1"],"visual_prompt":"real lab","motion":"pan_left","sfx_cue":"riser"},
                {"text":"बिना चुंबकीय असर वाले उपकरण लाए।","claim_ids":["c1"],"visual_prompt":"real cart","motion":"pan_right","sfx_cue":"boom"},
                {"text":"लकड़ी की गाड़ी आई।","claim_ids":["c1"],"visual_prompt":"real bullock cart","motion":"static","sfx_cue":"chime"},
                {"text":"एक सौ पचास का खर्च।","claim_ids":["c1"],"visual_prompt":"real payment","motion":"tilt_up","sfx_cue":"whoosh"},
            ]
        }
        failures = llm.v2_hard_failures(pkg, fact_packet)
        joined = " | ".join(failures)
        self.assertIn("adjacent scene lines repeat", joined)
        self.assertIn("non-magnetic setting miswritten as non-magnetic equipment", joined)
        self.assertIn("डेढ़ सौ", joined)



    def test_v2_audio_pad_and_mix_no_voice_clip(self):
        import math
        import shutil
        import wave
        from array import array
        from media import probe_duration
        from v2_audio import build_audio_mix
        if not shutil.which(CFG.ffmpeg_bin) or not shutil.which(CFG.ffprobe_bin):
            self.skipTest("FFmpeg and ffprobe required")
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            vo = td / "raw.wav"
            rate = 24000
            samples = array("h")
            # Real signal: leading silence, speech, internal breath/pause,
            # quiet final syllable, trailing silence. Do not mock the duration.
            for seconds, amplitude in ((.8, 0), (1, 9000), (.8, 0), (1, 9000), (.2, 300), (1.2, 0)):
                samples.extend(int(amplitude * math.sin(2 * math.pi * 220 * i / rate))
                               for i in range(round(seconds * rate)))
            with wave.open(str(vo), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(rate)
                wf.writeframes(samples.tobytes())
            words = [{"start": .8, "end": 1.8, "word": "one"},
                     {"start": 2.6, "end": 3.8, "word": "two"}]
            out = build_audio_mix(vo, words, [], td / "mix", CFG)
            padded = td / "mix" / "vo.wav"
            dur = probe_duration(padded, CFG)
            self.assertGreaterEqual(dur, 2.85)  # speech span includes internal pause
            self.assertAlmostEqual(dur, 0.05 + 3.0 + v2_audio.TRAILING_PAD_SECONDS, delta=.03)
            self.assertAlmostEqual(words[0]["start"], .05, delta=.01)
            self.assertAlmostEqual(probe_duration(out, CFG), dur, delta=.002)
            with wave.open(str(padded), "rb") as wf:
                data = array("h", wf.readframes(wf.getnframes()))
            self.assertEqual(max(abs(x) for x in data[-round(v2_audio.TRAILING_PAD_SECONDS * rate):]), 0)
            self.assertGreater(max(abs(x) for x in data[round(2.85 * rate):round(2.95 * rate)]), 50)
            self.assertGreater(max(abs(x) for x in data[round(.05 * rate):round(.15 * rate)]), 5000)
            self.assertEqual(max(abs(x) for x in data[:round(.04 * rate)]), 0)

    def test_v2_padded_voice_trims_only_ends(self):
        import inspect, v2_audio
        src = inspect.getsource(v2_audio._prepare_padded_voice)
        self.assertNotIn('stop_periods', src)
        self.assertIn('areverse', src)
        self.assertIn('start_duration=0', src)
        self.assertIn('start_threshold=-60dB', src)
        self.assertIn('start_silence=0', src)
        self.assertIn('adelay=50:all=1', src)
        self.assertIn('apad=pad_dur={TRAILING_PAD_SECONDS:.3f}', src)
        self.assertLessEqual(v2_audio.TRAILING_PAD_SECONDS, 0.1)

    def test_v2_renderer_finalize_no_shortest_and_extends_video(self):
        import shutil
        from utils import run_command
        from media import probe_duration
        if not shutil.which(CFG.ffmpeg_bin) or not shutil.which(CFG.ffprobe_bin):
            self.skipTest("FFmpeg and ffprobe required")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, audio, out = root / "raw.mp4", root / "audio.wav", root / "out.mp4"
            run_command([CFG.ffmpeg_bin, "-v", "error", "-y", "-f", "lavfi", "-i",
                         f"color=c=blue:s=96x160:r={v2_renderer.FPS}", "-t", "0.2", str(raw)])
            run_command([CFG.ffmpeg_bin, "-v", "error", "-y", "-f", "lavfi", "-i",
                         "sine=frequency=220:sample_rate=48000", "-t", "2.513", str(audio)])
            captions = v2_renderer.build_ass([], root / "captions.ass", CFG)
            with patch.object(v2_renderer, "run_command", wraps=run_command) as runner:
                v2_renderer._finalize(raw, captions, audio, out, root, CFG)
            command = runner.call_args.args[0]
            self.assertNotIn("-shortest", command)
            self.assertNotIn("-t", command)
            video_dur = float(run_command([
                CFG.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=duration", "-of", "default=nw=1:nk=1", str(out),
            ]).stdout.strip())
            self.assertGreaterEqual(video_dur, probe_duration(audio, CFG))
            self.assertLess(video_dur - probe_duration(audio, CFG), 1 / v2_renderer.FPS)

    def test_visual_rules_prompt_and_style_bible(self):
        self.assertIn('NO cropped heads, NO headless figures, NO deformed hands', llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn('NO foreign currency, NO US dollar bills', llm.V2_WRITER_SYSTEM_PROMPT)
        self.assertIn('DO NOT describe a close-up of hands exchanging currency notes', llm.V2_WRITER_SYSTEM_PROMPT)
        import v2_visuals
        self.assertIn('well-exposed warm golden dusk or clear natural daylight lighting', v2_visuals._EXPOSURE)
        self.assertIn('NO pitch-black crushed shadows, NO muddy darkness', v2_visuals._EXPOSURE)
        self.assertIn('Complete visible human heads', v2_visuals._ANATOMY)
        self.assertIn('NO foreign currency, NO US dollar bills', v2_visuals._REGIONAL)
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            for kind in ('documented', 'folklore', 'mystery'):
                folder = Path(td) / kind
                folder.mkdir()
                _, bible = v2_visuals._style_bible([{'kind': kind}], folder)
                for cue in ('well-exposed warm golden dusk', 'Complete visible human heads', 'NO US dollar bills'):
                    self.assertIn(cue, bible)
        cart = {'visual_prompt': 'wide shot of a wooden cart with a satellite, authentic Indian road'}
        face = {'visual_prompt': 'close-up face of the same protagonist, natural proportions'}
        self.assertFalse(v2_visuals._should_use_reference(cart, 1))
        self.assertTrue(v2_visuals._should_use_reference(face, 1))
        self.assertFalse(v2_visuals._should_use_reference({'visual_prompt': 'portrait of a scientist'}, 1))
        prompt = v2_visuals._shot_prompt(face, 1, 'style', use_reference=True)
        self.assertIn('distinct camera angle, completely new framing and distance from previous shot', prompt)
        self.assertNotIn('distinct camera angle', v2_visuals._shot_prompt(face, 1, 'style'))

    def test_alignment_mismatched_whisper_is_crash_proof(self):
        from v2_audio import align_words_v2_detailed
        script = ("?? ????? ???? ?? ????? ?????? ?? ?? ?? ???? ?? ????? ?? ???????? ?? " * 6).strip()
        script_tokens = script.split()[:76]
        script = " ".join(script_tokens)
        whisper = []
        t = 0.0
        noisy = ["ISRO", "APPLE", "150"] + [w for w in script_tokens[:82]]
        for i, w in enumerate(noisy[:85]):
            whisper.append({"word": w, "start": round(t, 3), "end": round(t + 0.18, 3)})
            t += 0.2
        with patch("v2_audio._groq_words", return_value=(whisper, "groq_words", "")), \
             patch("v2_audio.probe_duration", return_value=18.0):
            words, mode = align_words_v2_detailed(Path("fake.wav"), script, CFG, boundaries=[])
        self.assertEqual(len(words), len(script_tokens))
        self.assertIn(mode, {"groq_words_aligned", "groq_span_proportional"})
        prev = -0.01
        for item, token in zip(words, script_tokens):
            self.assertEqual(item["word"], token)
            self.assertGreaterEqual(item["start"], 0.0)
            self.assertLessEqual(item["end"], 18.0)
            self.assertGreater(item["end"], item["start"])
            self.assertGreaterEqual(item["start"] + 1e-6, prev)
            prev = item["end"]

    def test_alignment_duration_proportional_fallback_records_warning(self):
        from v2_audio import align_words_v2_detailed
        script = "?? ?? ???? ????? ???? ??????? ?????? ?? ?? ???? ??? ???? ?? ?? ???"
        with patch("v2_audio._groq_words", return_value=([], "groq_unavailable", "no words")), \
             patch("v2_audio.probe_duration", return_value=9.0):
            words, mode = align_words_v2_detailed(Path("fake.wav"), script, CFG, boundaries=[])
        self.assertEqual(mode, "duration_proportional")
        self.assertEqual(len(words), len(script.split()))
        self.assertTrue(all(w["end"] <= 9.0 for w in words))
        self.assertTrue(all(w["end"] > w["start"] for w in words))

    def test_v2_review_draft_not_scheduled(self):
        from types import SimpleNamespace
        from db import Database
        db = Database.__new__(Database)
        db.cfg = Mock()
        def insert(payload):
            if str(payload.get("status")) == "review":
                raise RuntimeError('new row violates check constraint "drafts_status_check"')
            return SimpleNamespace(execute=Mock(return_value=SimpleNamespace(data=[{"id": 77, **payload}])))
        drafts_table = SimpleNamespace(insert=Mock(side_effect=insert))
        db.client = SimpleNamespace(table=Mock(side_effect=lambda name: drafts_table if name == "drafts" else SimpleNamespace()))
        row = db.create_draft({"status": "review", "scheduled_for": "2026-01-01T00:00:00+00:00", "video_mode": "cinematic_story"})
        payload = drafts_table.insert.call_args_list[-1].args[0]
        self.assertIsNone(payload.get("scheduled_for"))
        self.assertNotEqual(payload.get("status"), "scheduled")

    def test_posted_topic_dedup_fingerprints(self):
        from types import SimpleNamespace
        from db import Database, _fingerprint, _topics_collide

        posted_hindi = {
            "title": "बैलगाड़ी पर इसरो का सैटेलाइट shorts",
            "metadata": {
                "fact_packet": {
                    "topic": "ISRO's APPLE Satellite and the Bullock-Cart Test",
                    "hook_terms": ["APPLE", "bullock cart", "non magnetic", "150"],
                }
            },
        }
        apple_candidate = {
            "title": "ISRO's APPLE Satellite and the Bullock-Cart Test",
            "source_video_id": "isro-apple-bullock-cart_fresh_999",
            "metadata": {"fact_packet": {"topic": "ISRO's APPLE Satellite and the Bullock-Cart Test"}},
        }
        fresh_candidate = {
            "title": "Chandrayaan-3's Shiv Shakti Landing Point",
            "source_video_id": "chandrayaan-3-shiv-shakti-point",
            "metadata": {"fact_packet": {"topic": "Chandrayaan-3's Shiv Shakti Landing Point"}},
        }
        fingerprints = [_fingerprint(posted_hindi)]
        self.assertTrue(_topics_collide(_fingerprint(apple_candidate), fingerprints[0]))
        self.assertFalse(_topics_collide(_fingerprint(fresh_candidate), fingerprints[0]))

        # Same story-bank ID or normalized title always collides, even if wording differs.
        self.assertTrue(_topics_collide(
            _fingerprint({"source_video_id": "isro-apple-bullock-cart_fresh_189284", "title": "Different title"}),
            _fingerprint({"source_video_id": "isro-apple-bullock-cart", "title": "Another title"}),
        ))
        self.assertTrue(_topics_collide(
            _fingerprint({"title": "Apollo Program!"}),
            _fingerprint({"title": "apollo program"}),
        ))
        self.assertFalse(_topics_collide(_fingerprint(fresh_candidate), _fingerprint(apple_candidate)))

        # Database.is_posted_topic consults posted drafts and completed ideas.
        db = Database.__new__(Database)
        def table(name):
            if name == "drafts":
                return SimpleNamespace(
                    select=Mock(return_value=SimpleNamespace(
                        eq=Mock(return_value=SimpleNamespace(limit=Mock(return_value=SimpleNamespace(
                            execute=Mock(return_value=SimpleNamespace(data=[posted_hindi]))
                        ))))
                    ))
                )
            return SimpleNamespace(
                select=Mock(return_value=SimpleNamespace(
                    eq=Mock(return_value=SimpleNamespace(limit=Mock(return_value=SimpleNamespace(
                        execute=Mock(return_value=SimpleNamespace(data=[]))
                    ))))
                ))
            )
        db.client = SimpleNamespace(table=Mock(side_effect=table))
        self.assertIsNotNone(db.is_posted_topic(apple_candidate))
        self.assertIsNone(db.is_posted_topic(fresh_candidate))

    def test_produce_blocks_duplicate_posted_topic(self):
        from api_server import StudioService

        idea = {
            "id": 638,
            "title": "ISRO's APPLE Satellite and the Bullock-Cart Test",
            "status": "queued",
            "source_video_id": "isro-apple-bullock-cart",
        }
        db = Mock()
        db.get_idea.return_value = idea
        db.count_drafts_today.return_value = 0
        db.daily_limit.return_value = 8
        db.is_posted_topic.return_value = {"title": "बैलगाड़ी पर इसरो का सैटेलाइट shorts"}
        with patch("db.Database", return_value=db):
            result = StudioService().produce(638)
        self.assertEqual(result["status"], "duplicate_topic")
        self.assertEqual(result["reason"], "duplicate_topic_apple_already_posted")
        db.skip_idea.assert_called_once_with(638, "duplicate_topic_apple_already_posted")

    def test_adjacent_hindi_stem_repetition(self):
        self.assertEqual(llm._v2_hindi_stem("अनोखा"), llm._v2_hindi_stem("अनोखे"))
        lines = [
            "तब वैज्ञानिकों ने इसका एक अनोखा जुगाड़ निकाला",
            "इस अनोखे काम के लिए बैलगाड़ी का किराया तय हुआ",
        ]
        failures = llm._v2_adjacent_stem_repeats(lines)
        self.assertTrue(any("adjacent scene lines repeat the same Hindi stem" in f for f in failures))
        clean = [
            "चंद्रयान तीन ने चाँद के दक्षिणी ध्रुव पर सफल लैंडिंग की",
            "शिव शक्ति पॉइंट पर रोवर ने मिट्टी के नमूने एकत्र किए",
        ]
        self.assertEqual(llm._v2_adjacent_stem_repeats(clean), [])

        natural = [
            "इसका मतलब था कि जीरो की जगह एक नियम बनाया गया",
            "इसके बाद उसी नियमों को आगे के गणित में अपनाया गया",
        ]
        self.assertEqual(llm._v2_adjacent_stem_repeats(natural), [])

    def test_style_bible_includes_diversity_and_wardrobe(self):
        import v2_visuals
        with tempfile.TemporaryDirectory() as tmp:
            name, text = v2_visuals._style_bible(
                [{"topic": "Chandrayaan-3's Shiv Shakti Landing Point"}], Path(tmp)
            )
            self.assertTrue(name)
            self.assertIn(v2_visuals._DIVERSITY, text)
            self.assertIn("distinct varied human faces, ages, and shirt colors (no clone crowds)", text)
            self.assertIn("never saree-like drapes on men", text)
            saved = (Path(tmp) / "style_bible.txt").read_text(encoding="utf-8")
            self.assertTrue(saved.startswith(name))
            self.assertIn(v2_visuals._DIVERSITY, saved)

    def test_flux_prompts_for_unrelated_space_story_have_zero_apple_leak(self):
        import v2_visuals
        forbidden = ("bullock", "cart", "1980s", "gold-foil", "gold foil", "drum satellite", "APPLE")
        shots = [
            {
                "topic": "Aditya-L1 Parked at a Space Balance Point",
                "story_kind": "documented",
                "visual_prompt": "Aditya-L1 spacecraft with solar panels near the Sun-Earth L1 point, ISRO mission control",
                "text": "आदित्य-एलवन सूरज के पास L1 बिंदु पर स्थिर है",
            },
            {
                "topic": "Aditya-L1 Parked at a Space Balance Point",
                "story_kind": "documented",
                "visual_prompt": "scientists monitoring solar magnetic field data at ISRO control room",
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            name, bible = v2_visuals._style_bible(shots, Path(td))
            self.assertTrue(name)
            prompts = [bible]
            prompts.extend(
                v2_visuals._shot_prompt(shot, idx, bible, use_reference=False)
                for idx, shot in enumerate(shots)
            )
            for prompt in prompts:
                low = prompt.lower()
                for term in forbidden:
                    self.assertNotIn(term.lower(), low, f"APPLE leak {term!r} in FLUX prompt")
            self.assertIn("THIS story's fact_packet", bible)
            self.assertIn("never invent props, vehicles, or hardware from other stories", bible)

        # Shared writer / QA / repair prompts must not prime unrelated stories with APPLE props.
        shared_prompts = [
            llm.V2_WRITER_SYSTEM_PROMPT,
            llm.V2_QA_SYSTEM_PROMPT,
            llm._V2_WORD_REPAIR_SYSTEM_PROMPT,
            llm._V2_QA_REPAIR_SYSTEM_PROMPT,
        ]
        for prompt in shared_prompts:
            low = prompt.lower()
            for term in forbidden:
                self.assertNotIn(term.lower(), low, f"APPLE leak {term!r} in shared prompt")

        # Story-conditional guidance stays dormant for a modern Aditya-L1 packet
        # (even when it mentions the Sun's magnetic field).
        packet = {
            "topic": "Aditya-L1 Parked at a Space Balance Point",
            "claims": [{"fact_id": "c1", "statement": "Aditya-L1 studies the Sun's magnetic field from L1."}],
            "allowed_quantities": ["2", "2023"],
        }
        fact_text = llm._v2_fact_text(packet)
        for term in forbidden:
            self.assertNotIn(term.lower(), fact_text.lower())
        self.assertNotIn("MAGNETIC-SETTING RULE", fact_text)
        self.assertNotIn("WOODEN-CART RULE", fact_text)
        self.assertNotIn("150 QUANTITY RULE", fact_text)

        # Deterministic checks stay dormant on an unrelated story too.
        unrelated = {
            "script": "आदित्य एलवन अब सूरज के पास टिका है " * 4,
            "scenes": [
                {"text": "आदित्य एलवन अब सूरज के पास टिका है",
                 "claim_ids": ["c1"], "visual_prompt": "spacecraft at L1", "motion": "punch_in", "sfx_cue": "boom"}
                for _ in range(6)
            ],
        }
        unrelated["script"] = " ".join(s["text"] for s in unrelated["scenes"])
        joined_failures = " | ".join(llm.v2_hard_failures(unrelated, packet))
        self.assertNotIn("non-magnetic", joined_failures)
        self.assertNotIn("डेढ़ सौ", joined_failures)
        self.assertNotIn("एक सौ पचास", joined_failures)

    def test_narration_and_plate_hash_determinism(self):
        script = "आदित्य एलवन सूरज के पास L1 बिंदु पर तैनात है।"
        expected_voice = hashlib.sha256(
            f"gemini-3.8-flash-tts|Kore|{script}".encode("utf-8")
        ).hexdigest()
        self.assertEqual(stage_cache.narration_hash("gemini-3.8-flash-tts", "Kore", script), expected_voice)
        self.assertNotEqual(
            stage_cache.narration_hash("gemini-3.8-flash-tts", "Kore", script),
            stage_cache.narration_hash("gemini-3.8-flash-tts", "Kore", script + " "),
        )
        self.assertNotEqual(
            stage_cache.narration_hash("gemini-3.8-flash-tts", "Kore", script),
            stage_cache.narration_hash("gemini-3.8-flash-tts", "Puck", script),
        )
        prompt = "ISRO observatory at dawn, wide shot"
        ref_hash = stage_cache.raw_bytes_hash(b"reference-image-bytes")
        expected_plate = hashlib.sha256(
            f"{v2_visuals.KLEIN_MODEL}|720x1280|6200|{ref_hash}|{prompt}".encode("utf-8")
        ).hexdigest()
        self.assertEqual(
            stage_cache.plate_hash(v2_visuals.KLEIN_MODEL, 720, 1280, 6200, ref_hash, prompt),
            expected_plate,
        )
        self.assertNotEqual(
            stage_cache.plate_hash(v2_visuals.KLEIN_MODEL, 720, 1280, 6200, ref_hash, prompt),
            stage_cache.plate_hash(v2_visuals.KLEIN_MODEL, 512, 896, 6200, ref_hash, prompt),
        )
        self.assertNotEqual(
            stage_cache.plate_hash(v2_visuals.KLEIN_MODEL, 720, 1280, 6200, ref_hash, prompt),
            stage_cache.plate_hash(v2_visuals.KLEIN_MODEL, 720, 1280, 6200, "", prompt),
        )

    def test_balanced_profile_sizes_and_compact_reference(self):
        cfg = replace(CFG, v2_visual_profile="balanced", v2_hero_size="720x1280")
        profile = quota.visual_profile(cfg)
        self.assertEqual(profile["hero"], (720, 1280))
        self.assertEqual(profile["insert"], (512, 896))
        self.assertLessEqual(max(profile["ref_max"], 0), 384)
        hero_cfg = replace(cfg, v2_hero_size="864x1536")
        self.assertEqual(quota.visual_profile(hero_cfg)["hero"], (864, 1536))

        shots = [{"visual_prompt": f"wide view of ancient stepwell in scene {i}"} for i in range(6)]
        shots[2]["visual_prompt"] = "close-up face of the same protagonist, natural proportions"
        sizes = [v2_visuals.shot_size(shot, idx, len(shots), profile) for idx, shot in enumerate(shots)]
        self.assertEqual(sizes[0], (720, 1280))  # hook
        self.assertEqual(sizes[5], (720, 1280))  # reveal
        self.assertEqual(sizes[2], (720, 1280))  # character continuity
        for idx in (1, 3, 4):
            self.assertEqual(sizes[idx], (512, 896), f"insert scene {idx + 1}")

        with Image.new("RGB", (900, 900), (40, 60, 80)) as big:
            buf = io.BytesIO()
            big.save(buf, format="PNG")
        files, _headers = v2_visuals.build_flux_multipart("a stepwell", reference_bytes=buf.getvalue())
        self.assertIn("input_image_0", files)
        with Image.open(io.BytesIO(files["input_image_0"][1])) as ref:
            self.assertLessEqual(max(ref.size), 384)

    def test_choose_visual_profile_thresholds(self):
        economy_need, balanced_need = quota.balance_thresholds(CFG)
        self.assertLess(economy_need, balanced_need)
        self.assertEqual(quota.choose_visual_profile(balanced_need * 6, 2, CFG), "balanced")
        self.assertEqual(quota.choose_visual_profile((economy_need + balanced_need) / 2 * 2, 2, CFG), "economy")
        self.assertEqual(quota.choose_visual_profile(0, 1, CFG), "economy")
        self.assertEqual(quota.choose_visual_profile(None, 1, CFG), "balanced")
        self.assertLess(
            quota.estimate_short_neurons("balanced", config=CFG),
            quota.estimate_short_neurons("premium", config=CFG),
        )

    def test_narration_cache_reuses_valid_voice_and_counts_tts_requests(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(24_000)
            handle.writeframes(b"\x00" * (24_000 * 2 * 4))  # 4s mono WAV
        body = {"steps": [{"content": [{"data": base64.b64encode(buf.getvalue()).decode("ascii")}]}]}
        response = Mock(status_code=200)
        response.json.return_value = body
        script = "आदित्य एलवन सूरज के पास L1 बिंदु पर तैनात है और सौर तूफानों का अध्ययन करता है।"
        cfg = replace(CFG, gemini_api_key="test-only", sarvam_api_key="", v2_stage_cache_enabled=True)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(v2_audio.requests, "post", return_value=response) as post:
                stats1 = {}
                voice1 = v2_audio.synthesize_v2_voice(script, root / "voice1.wav", cfg, cache_dir=root / "cache", stats=stats1)
                self.assertEqual(voice1["tts_requests"], 1)
                self.assertFalse(voice1["cache_hit"])
                self.assertEqual(stats1["tts_requests"], 1)
                stats2 = {}
                voice2 = v2_audio.synthesize_v2_voice(script, root / "voice2.wav", cfg, cache_dir=root / "cache", stats=stats2)
                self.assertEqual(voice2["tts_requests"], 0)
                self.assertTrue(voice2["cache_hit"])
                self.assertEqual(post.call_count, 1)
                voice3 = v2_audio.synthesize_v2_voice(script + " नया वाक्य।", root / "voice3.wav", cfg, cache_dir=root / "cache")
                self.assertEqual(voice3["tts_requests"], 1)
                self.assertEqual(post.call_count, 2)

    def test_plate_stage_cache_reuses_only_matching_inputs(self):
        buf = io.BytesIO()
        with Image.new("RGB", (512, 896), (37, 51, 73)) as plate:
            plate.save(buf, format="PNG")
        png = buf.getvalue()
        response = Mock(status_code=200, content=png, headers={"content-type": "image/png"})
        shots = [{"visual_prompt": f"ancient observatory courtyard, view {i}"} for i in range(6)]
        cfg = replace(CFG, v2_stage_cache_enabled=True)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(v2_visuals.requests, "post", return_value=response) as post, \
                 patch.object(v2_visuals, "_checkpoint"):
                stats1 = {}
                images1, _ = v2_visuals.generate_scene_images(shots, root / "run1", cfg, cache_dir=root / "cache", stats=stats1)
                self.assertEqual(len(images1), 6)
                self.assertEqual(stats1["flux_requests"], 6)
                self.assertEqual(stats1["plate_cache_hits"], 0)
                stats2 = {}
                v2_visuals.generate_scene_images(shots, root / "run2", cfg, cache_dir=root / "cache", stats=stats2)
                self.assertEqual(stats2["flux_requests"], 0)
                self.assertEqual(stats2["plate_cache_hits"], 6)
                self.assertEqual(post.call_count, 6)
                shots[2] = dict(shots[2], visual_prompt="brass telescope inside a stone dome")
                stats3 = {}
                v2_visuals.generate_scene_images(shots, root / "run3", cfg, cache_dir=root / "cache", stats=stats3)
                self.assertEqual(stats3["flux_requests"], 1)
                self.assertEqual(stats3["plate_cache_hits"], 5)

    def test_groq_429_honours_retry_after_and_records_headers(self):
        rate = Mock(status_code=429, headers={"Retry-After": "2", "x-ratelimit-remaining-requests": "0"})
        ok = Mock(status_code=200, headers={"x-ratelimit-remaining-requests": "30"})
        ok.json.return_value = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        with patch.object(llm.requests, "post", side_effect=[rate, ok]), \
             patch.object(llm.time, "sleep") as sleep:
            data = llm._groq_v2_chat(
                [{"role": "user", "content": "hi"}],
                replace(CFG, groq_api_key="test-only"),
                schema=None,
            )
        self.assertEqual(data, {"ok": True})
        sleep.assert_called_once_with(2.0)
        self.assertEqual(llm.last_groq_headers()["x-ratelimit-remaining-requests"], "30")
        self.assertEqual(llm._v2_retry_delay(rate, 0), 2.0)
        self.assertEqual(llm._v2_retry_delay(Mock(headers={"Retry-After": "999"}), 0), 60.0)

    def test_quota_ledger_writes_controller_logs(self):
        db = Mock()
        with patch("db.Database", return_value=db):
            quota.record_quota_ledger(
                {"stage": "v2_quota_ledger", "estimated_neurons": 12.34, "tts_requests": 1},
                CFG,
            )
        row = db.client.table.return_value.insert.call_args[0][0]
        self.assertEqual(row["checks"]["v2_quota_ledger"]["estimated_neurons"], 12.34)
        self.assertEqual(row["checks"]["v2_quota_ledger"]["tts_requests"], 1)

    def test_v2_upload_payload_declares_synthetic_media(self):
        draft = {
            "id": 7,
            "title": "Aditya-L1 at Sun-Earth L1",
            "description": "ISRO solar mission",
            "video_mode": "cinematic_story",
            "tags": ["v2", "cinematic_story", "isro"],
            "status": "review",
        }
        meta = uploader.build_upload_metadata(draft)
        self.assertIs(meta["status"]["containsSyntheticMedia"], True)
        self.assertEqual(meta["status"]["privacyStatus"], "public")
        self.assertNotIn("v2", meta["snippet"]["tags"])

        db = Mock()
        db.get_settings.return_value = {
            "auto_publish": True, "v2_auto_publish": True, "mode": "autopilot", "youtube_connected": True,
        }
        db.client.table.return_value.update.return_value.eq.return_value.is_.return_value.is_.return_value.in_.return_value.execute.return_value.data = [draft]
        init = Mock(ok=True, headers={"location": "https://upload.example/session"})
        put = Mock(ok=True)
        put.json.return_value = {"id": "abc123"}
        with patch.object(uploader, "_valid_access_token", return_value="fake-token"), \
             patch.object(uploader, "_video_bytes", return_value=b"x" * 20_000), \
             patch.object(uploader.requests, "post", return_value=init) as post, \
             patch.object(uploader.requests, "put", return_value=put):
            result = uploader.publish_draft(db, draft, allow_v2=True)
        self.assertTrue(result["published"])
        sent = post.call_args.kwargs["json"]
        self.assertIs(sent["status"]["containsSyntheticMedia"], True)


if __name__ == "__main__":
    unittest.main()

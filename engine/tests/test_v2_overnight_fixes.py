"""Regression tests for the Dec 23 overnight V2 backend fixes."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api_server
import cloud_scout
import db as db_module
import llm
import producer
import quota
import v2_renderer
import v2_visuals
from config import CFG


def _valid_package(scene_texts: list[str]) -> dict:
    return {
        "title": "टेस्ट #Shorts",
        "hook_headline": "सिग्नल में दिक्कत!",
        "script": " ".join(scene_texts),
        "scenes": [
            {
                "text": scene_texts[i],
                "visual_prompt": "cinematic field test at sunrise, real engineers",
                "claim_ids": ["c1"],
                "motion": "punch_in",
                "sfx_cue": "boom",
            }
            for i in range(6)
        ],
    }


_SCENE_TEXTS = [
    "सैटेलाइट का टेस्ट हुआ सिग्नल में बड़ी दिक्कत आई",
    "मैदान में टीम पहुंची रुकावट का हल खोजा",
    "लकड़ी की गाड़ी लाए चुंबकीय असर न हो",
    "टेस्ट साफ चला सिग्नल मिला टीम को राहत",
    "असल वजह समझ आई गलत जगह थी पकड़",
    "जुगाड़ से रास्ता साफ हुआ सच ये है हाँ या ना?",
]


class OvernightFixesTests(unittest.TestCase):
    def test_hindi_number_word_and_digit_equivalence_1_to_100(self):
        for digit, word in (("14", "चौदह"), ("1", "एक"), ("51", "इक्यावन"), ("99", "निन्यानबे")):
            with self.subTest(digit=digit, word=word):
                self.assertIn(word, llm._V2_HINDI_NUMBER_WORDS)
                self.assertEqual(llm._V2_NUM_WORDS[word], float(digit))
                # Digit in fact packet accepts Hindi word in script and vice versa.
                ok_word, reasons_word = llm._v2_has_unsupported_number_or_fact(
                    word, {"allowed_quantities": [digit]}
                )
                self.assertFalse(ok_word, reasons_word)
                ok_digit, reasons_digit = llm._v2_has_unsupported_number_or_fact(
                    digit, {"allowed_quantities": [word]}
                )
                self.assertFalse(ok_digit, reasons_digit)
        # Un-grounded 14 must still be rejected when facts only support 24/2014.
        blocked, reasons = llm._v2_has_unsupported_number_or_fact(
            "चौदह", {"allowed_quantities": ["24", "2014"]}
        )
        self.assertTrue(blocked)
        self.assertTrue(any("चौदह" in reason for reason in reasons))

    def test_bilingual_scientist_and_hook_term_equivalence(self):
        self.assertTrue(cloud_scout._term_present("scientist", "वैज्ञानिक ने अंतरिक्ष कार्यक्रम बनाया।"))
        self.assertTrue(cloud_scout._term_present("वैज्ञानिक", "Vikram Sarabhai was a scientist."))
        self.assertTrue(cloud_scout._term_present("ISRO", "भारतीय अंतरिक्ष अनुसंधान संगठन इसरो"))
        self.assertFalse(cloud_scout._term_present("scientist", "मैदान में टीम पहुंची।"))
        packet = {"facts": [{"statement": "वैज्ञानिक ने भारत का अंतरिक्ष कार्यक्रम बनाया।"}]}
        self.assertEqual(cloud_scout.missing_hook_terms(["scientist", "ISRO", "India"], packet), [])

        # Exact phrases from the overnight skips must match their curated facts.
        cases = (
            (["Sardar Patel"], "It depicts Sardar Vallabhbhai Patel."),
            (["ancient India"], "Chaturanga was an ancient board game played in India."),
            (["sea bridge"], "Pamban Bridge carries rail traffic over the sea."),
            (["India Post"], "India introduced the Postal Index Number system."),
            (["Homi Bhabha", "nuclear program"],
             "Homi Jehangir Bhabha built India's atomic energy program and nuclear science efforts."),
            (["maze"], "Its symmetrical terraces of steps form a stepwell."),
            (["ISRO", "scientist"],
             "Vikram Sarabhai shaped India's space program and space research efforts."),
        )
        for terms, statement in cases:
            with self.subTest(terms=terms):
                self.assertEqual(
                    cloud_scout.missing_hook_terms(terms, {"facts": [{"statement": statement}]}),
                    [],
                )

    def test_curated_fact_packet_survives_fetch_failure(self):
        entry = {
            "id": "smiling-buddha",
            "title": "Smiling Buddha",
            "source_url": "https://example.com/blocked",
            "facts": [{"fact_id": "pokhran-date", "statement": "India conducted its first nuclear test on 18 May 1974."}],
        }
        with patch.object(cloud_scout, "_get", side_effect=TimeoutError):
            packet = cloud_scout.retrieve_fact_packet(entry)
        self.assertTrue(packet["facts"])
        self.assertIn("18 May 1974", packet["source_excerpt"])

    def test_grounded_77_passes_with_warning_but_ungrounded_is_blocked(self):
        package = _valid_package(_SCENE_TEXTS)
        fact_packet = {"facts": [{"fact_id": "c1", "statement": "सैटेलाइट का टेस्ट हुआ सिग्नल में दिक्कत पता चला", "allowed_quantities": []}]}
        cfg = replace(CFG, groq_api_key="g")
        grounded_review = {
            "hook": 11, "incident": 12, "factual_grounding": 25,
            "spoken_hindi_grammar": 17, "visual_potential": 6, "payoff": 6,
            "has_unsupported_number_or_fact": False,
            "reason": "Cleanly grounded Hindi script.",
            "hard_failures": [],
        }
        with patch.object(llm, "_groq_v2_chat", return_value=grounded_review):
            verdict = llm.score_v2_quality(package, fact_packet, cfg)
        self.assertEqual(verdict["score"], 77)
        self.assertEqual(verdict["grounding"], 25)
        self.assertTrue(verdict["passed"])
        self.assertTrue(any("75/100 grounded allowance" in w for w in verdict["qa_warnings"]))
        self.assertTrue(producer._v2_qa_gate_passed(verdict, package, fact_packet))

        # Any unsupported number/fact still blocks regardless of total score.
        ungrounded_review = {**grounded_review, "has_unsupported_number_or_fact": True}
        with patch.object(llm, "_groq_v2_chat", return_value=ungrounded_review):
            blocked = llm.score_v2_quality(package, fact_packet, cfg)
        self.assertFalse(blocked["passed"])
        self.assertFalse(producer._v2_qa_gate_passed(blocked, package, fact_packet))

        # 25/25 grounding at 70/100 is still rejected.
        low_review = {**grounded_review, "hook": 8, "incident": 8, "payoff": 3}
        with patch.object(llm, "_groq_v2_chat", return_value=low_review):
            low = llm.score_v2_quality(package, fact_packet, cfg)
        self.assertEqual(low["score"], 67)
        self.assertFalse(low["passed"])
        self.assertFalse(producer._v2_qa_gate_passed(low, package, fact_packet))

        # Below 25/25 grounding, 77/100 still fails the 80-point gate.
        mid_grounding = {**grounded_review, "factual_grounding": 20}
        with patch.object(llm, "_groq_v2_chat", return_value=mid_grounding):
            mid = llm.score_v2_quality(package, fact_packet, cfg)
        self.assertEqual(mid["score"], 72)
        self.assertFalse(mid["passed"])

    def test_stale_processing_lock_released_to_queued_with_reason(self):
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        rows = [{"id": 801, "processing_job_id": "ghost"}]
        idea_table = Mock()
        idea_table.select.return_value.eq.return_value.or_.return_value.execute.return_value.data = rows
        updates: list[dict] = []
        idea_table.update.side_effect = lambda patch: (updates.append(patch), idea_table)[1]
        idea_table.eq.return_value.eq.return_value.execute.return_value.data = []

        database = db_module.Database.__new__(db_module.Database)
        database.client = Mock()
        database.client.table.side_effect = lambda name: idea_table
        database._has_deliverable_draft = Mock(return_value=False)

        with patch.object(db_module, "utc_now", return_value=now):
            released = database.recover_stale_claims(stale_minutes=25)

        self.assertEqual(released, 1)
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["status"], "queued")
        self.assertIsNone(updates[0]["processing_job_id"])
        self.assertIsNone(updates[0]["processing_started_at"])
        self.assertIn("stale_processing_lock_released", updates[0]["skip_reason"])
        self.assertIn("25m", updates[0]["skip_reason"])
        # Cutoff must be ~25 min and filter both processing_started_at/created_at.
        cutoff = (now - timedelta(minutes=25)).isoformat()
        idea_table.select.return_value.eq.return_value.or_.assert_called_once_with(
            f"processing_started_at.lt.{cutoff},and(processing_started_at.is.null,created_at.lt.{cutoff})"
        )
        idea_table.update.assert_called_once()

    def test_stale_claim_with_deliverable_draft_marks_completed(self):
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        idea_table = Mock()
        idea_table.select.return_value.eq.return_value.or_.return_value.execute.return_value.data = [{"id": 803}]
        idea_table.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        database = db_module.Database.__new__(db_module.Database)
        database.client = Mock()
        database.client.table.return_value = idea_table
        database._has_deliverable_draft = Mock(return_value=True)
        with patch.object(db_module, "utc_now", return_value=now):
            self.assertEqual(database.recover_stale_claims(), 1)
        patch_sent = idea_table.update.call_args.args[0]
        self.assertEqual(patch_sent["status"], "completed")
        self.assertNotIn("skip_reason", patch_sent)

    def test_autopilot_cycle_runs_stale_claim_recovery_before_produce(self):
        fake_db = Mock()
        fake_db.cleanup_old_render_storage.return_value = {"checked": 0, "deleted": 0, "skipped": 0}
        service = Mock()
        service.produce.return_value = {"status": "idle"}
        service.scout.return_value = {"count": 0}
        with patch("db.Database", return_value=fake_db):
            result = api_server.run_autopilot_cycle(service, __import__("threading").Lock(), 70)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["produce"]["status"], "idle")
        fake_db.recover_stale_claims.assert_called_once_with()

    def test_balanced_six_plate_neuron_estimator(self):
        # 4 hero 720x1280 (6 output tiles each) + 2 insert 512x896 (2 tiles each)
        # = 28 tiles * 26.05 = 729.4 output neurons, plus 5.37 per input ref tile.
        self.assertEqual(quota.NEURONS_PER_512_OUTPUT_TILE, 26.05)
        self.assertEqual(quota.NEURONS_PER_512_TILE, 5.37)
        self.assertEqual(quota.estimate_flux_neurons(720, 1280), 156.3)
        self.assertEqual(quota.estimate_flux_neurons(512, 896), 52.1)
        self.assertEqual(quota.estimate_flux_neurons(720, 1280, ref_count=1), 161.67)
        estimated = quota.estimate_short_neurons("balanced", hero_count=4, ref_count=0, config=CFG)
        self.assertAlmostEqual(estimated, 729.4, places=2)
        with_refs = quota.estimate_short_neurons("balanced", hero_count=4, ref_count=4, config=CFG)
        self.assertAlmostEqual(with_refs, 729.4 + 4 * 5.37, places=2)
        economy_need, balanced_need = quota.balance_thresholds(CFG)
        self.assertGreater(balanced_need, economy_need)
        self.assertGreater(balanced_need, 729.4)

    def test_v2_visuals_accumulates_per_plate_neurons(self):
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), "white").save(buf, format="PNG")
        payload = buf.getvalue()
        shots = [{"visual_prompt": f"scene {i}"} for i in range(6)]
        shots[2]["visual_prompt"] = "close-up face of the same protagonist"
        stats: dict = {}
        with patch.object(v2_visuals, "_generate_one", return_value=(payload, v2_visuals.KLEIN_MODEL, False, 1)):
            images, _summary = v2_visuals.generate_scene_images(
                shots, Path(tempfile.mkdtemp(prefix="klipr_neuron_test_")), CFG, stats=stats,
            )
        self.assertEqual(len(images), 6)
        self.assertEqual(stats["flux_requests"], 6)
        # Per-plate cost must match the conservative per-axis tile formula.
        prof = quota.visual_profile(CFG)
        expected = round(sum(
            quota.estimate_flux_neurons(
                *v2_visuals.shot_size(shot, idx, len(shots), prof),
                ref_count=1 if v2_visuals._should_use_reference(shot, idx) and idx > 0 else 0,
            )
            for idx, shot in enumerate(shots)
        ), 2)
        self.assertAlmostEqual(stats["estimated_neurons"], expected, places=2)
        self.assertAlmostEqual(stats["estimated_full_neurons"], expected, places=2)
        self.assertGreater(stats["estimated_neurons"], 500.0)

    def test_checkpoint_persists_only_key_stages(self):
        for stage in (
            "evidence_gate_pass", "voiceover", "plate_1", "plate_6",
            "final_mux", "duration_verified", "upload", "evidence_gate_fail",
        ):
            self.assertTrue(v2_renderer._should_persist_checkpoint(stage), stage)
        for stage in (
            "render_start", "captions_ready", "plate_1_loaded", "beat_1_rendered",
            "plate_1_generate_start", "plate_1_generate_done", "voiceover_start",
            "concat_start", "caption_burn_final_mux_done", "upload_done",
        ):
            self.assertFalse(v2_renderer._should_persist_checkpoint(stage), stage)


if __name__ == "__main__":
    unittest.main()

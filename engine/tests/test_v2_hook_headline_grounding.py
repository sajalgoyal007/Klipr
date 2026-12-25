"""Offline tests for English-only fact-packet hook badges and QA quantity rules."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cloud_scout
import llm


_ENGLISH_PACKET = {
    "topic": "India's PIN Code System Started in 1972",
    "kind": "documented",
    "source_excerpt": "",
    "allowed_quantities": ["15", "1972"],
    "facts": [
        {
            "fact_id": "pin-introduced",
            "statement": "India introduced the Postal Index Number system on 15 August 1972.",
            "allowed_quantities": ["15", "1972"],
        },
        {
            "fact_id": "pin-digits",
            "statement": "A PIN code uses six digits to identify postal delivery areas.",
            "allowed_quantities": [],
        },
    ],
    "claims": [
        {
            "fact_id": "pin-introduced",
            "statement": "India introduced the Postal Index Number system on 15 August 1972.",
            "allowed_quantities": ["15", "1972"],
        },
    ],
}

_SCENES = [
    "15 अगस्त 1972 को भारत में पिन कोड शुरू हुआ",
    "छह अंकों से डाक की छँटाई आसान हो गई थी",
    "पहला अंक देश का बड़ा हिस्सा बताता है",
    "अगला अंक ज़िले को दिखाता है सीधे",
    "आख़िरी अंक इलाके का पता देता है",
    "आज भी यही नंबर चलता है सच या झूठ",
]
_SCRIPT = " ".join(_SCENES)


def _pkg(headline: str, script: str = _SCRIPT) -> dict:
    return {
        "title": "पिन कोड #Shorts",
        "hook_headline": headline,
        "hook_line": _SCENES[0],
        "script": script,
        "scenes": [
            {
                "text": text,
                "visual_prompt": "cinematic Indian post office, real people, natural light",
                "claim_ids": ["pin-introduced"],
                "motion": "punch_in",
                "sfx_cue": "boom",
            }
            for text in _SCENES
        ],
    }


class HookHeadlineEnglishPacketTests(unittest.TestCase):
    def test_english_only_packet_accepts_grounded_badge_and_rejects_bad_numbers(self):
        self.assertEqual(llm._v2_fact_corpus(_ENGLISH_PACKET)[1], set())
        self.assertEqual(
            llm.sanitize_hook_headline("1972 पिन कोड", _ENGLISH_PACKET, script_text=_SCRIPT),
            "1972 पिन कोड!",
        )
        self.assertEqual(
            llm.sanitize_hook_headline("15 अगस्त पिन कोड", _ENGLISH_PACKET, script_text=_SCRIPT),
            "15 अगस्त पिन कोड!",
        )
        for invented, banned in (
            ("1972 पिन कोड 50", "50"),   # unapproved digit
            ("1973 पिन कोड", "1973"),    # near-miss year
            ("104 पिन कोड", "104"),      # unapproved digit
            ("आधा पिन कोड", "आधा"),      # unapproved Hindi number word (0.5)
            ("सत्रह पिन कोड", "सत्रह"),  # unapproved Hindi number word (17)
        ):
            with self.subTest(invented=invented):
                badge = llm.sanitize_hook_headline(
                    invented, _ENGLISH_PACKET, script_text=_SCRIPT
                )
                self.assertNotIn(banned, badge)
                blocked, _ = llm._v2_has_unsupported_number_or_fact(badge, _ENGLISH_PACKET)
                self.assertFalse(blocked)
        for wholly_ungrounded in (
            "जादू टोना रहस्य",   # content words absent from validated script
            "PINcode पिन कोड",   # Latin letters
            "1972",              # fewer than 3 words, no fallback text
        ):
            with self.subTest(wholly_ungrounded=wholly_ungrounded):
                self.assertEqual(
                    llm.sanitize_hook_headline(
                        wholly_ungrounded, _ENGLISH_PACKET, script_text=_SCRIPT
                    ),
                    "",
                )
        self.assertEqual(llm.v2_hard_failures(_pkg("1972 पिन कोड!"), _ENGLISH_PACKET), [])
        failures = " | ".join(
            llm.v2_hard_failures(_pkg("1972 पिन कोड 50!"), _ENGLISH_PACKET)
        )
        self.assertIn("hook_headline must be", failures)

    def test_story_bank_dry_scan_no_systemic_headline_block(self):
        """Offline dry-scan across the local curated bank (zero network/LLM calls)."""
        entries = cloud_scout.load_story_bank()
        self.assertGreaterEqual(len(entries), 50)
        script = "सैटेलाइट का टेस्ट हुआ सिग्नल में दिक्कत पता चली"
        accepted = 0
        rejected_unapproved = 0
        for entry in entries:
            packet = cloud_scout._packet_from_entry(entry, fetch=False)
            badge = llm.sanitize_hook_headline(
                "सिग्नल में दिक्कत", packet, script_text=script
            )
            if badge:
                accepted += 1
            bad = llm.sanitize_hook_headline(
                "सिग्नल में दिक्कत 1900", packet, script_text=script
            )
            if "1900" not in bad:
                rejected_unapproved += 1
        self.assertGreaterEqual(accepted, len(entries) - 2)
        self.assertEqual(rejected_unapproved, len(entries))

    def test_qa_and_repair_instructions_forbid_unsupported_quantities(self):
        self.assertIn(
            "NEVER demand, suggest, or reward a new percentage",
            llm.V2_QA_SYSTEM_PROMPT,
        )
        self.assertIn("allowed_quantities", llm.V2_QA_SYSTEM_PROMPT)
        self.assertIn(
            "IGNORE any reviewer suggestion",
            llm._V2_QA_REPAIR_SYSTEM_PROMPT,
        )
        self.assertIn("48–60", llm._V2_QA_REPAIR_SYSTEM_PROMPT)
        self.assertIn("46–62", llm._V2_QA_REPAIR_SYSTEM_PROMPT)
        import inspect
        self.assertIn(
            "IGNORE any reviewer suggestion to add a percentage",
            inspect.getsource(llm._v2_repair_texts),
        )
        self.assertIn("48-60", inspect.getsource(llm._v2_repair_texts))
        self.assertIn("46-62", inspect.getsource(llm._v2_repair_texts))
        self.assertIn("ALLOWED QUANTITIES", llm._v2_fact_text(_ENGLISH_PACKET))


class ApprovedDesignationGuardTests(unittest.TestCase):
    """Fix 3: only digits inside exact approved alphanumeric designations are exempt."""

    _PACKET = {
        "topic": "PSLV-C37 Launched 104 Satellites in One Go",
        "allowed_quantities": ["15", "2017", "104"],
        "hook_terms": ["PSLV-C37", "104 satellites", "15 February", "2017", "Sriharikota"],
        "facts": [
            {
                "fact_id": "pslv-launch",
                "statement": "ISRO launched the PSLV-C37 mission on 15 February 2017 from Sriharikota.",
                "allowed_quantities": ["15", "2017"],
            },
            {
                "fact_id": "pslv-count",
                "statement": "The PSLV-C37 mission carried 104 satellites in a single launch.",
                "allowed_quantities": ["104"],
            },
        ],
        "claims": [],
    }

    def test_approved_designation_extracted_exactly(self):
        self.assertEqual(llm._v2_approved_designations(self._PACKET), {"PSLV-C37"})

    def test_approved_designation_forms_pass(self):
        for text in (
            "श्रीहरिकोटा से पीएसएलवी-सी३७ ने उड़ान भरी",
            "श्रीहरिकोटा से PSLV-C37 ने उड़ान भरी",
            "श्रीहरिकोटा से पीएसएलवी-सी37 ने उड़ान भरी",
            "श्रीहरिकोटा से सी३७ ने उड़ान भरी",
            "श्रीहरिकोटा से सी37 ने उड़ान भरी",
            "श्रीहरिकोटा से C37 ने उड़ान भरी",
            "एक ही रॉकेट से इसरो ने छोड़े १०४ सैटेलाइट! यह पंद्रह फरवरी २०१७ को हुआ। "
            "श्रीहरिकोटा से पीएसएलवी-सी३७ ने उड़ान भरी थी।",
        ):
            with self.subTest(text=text):
                blocked, reasons = llm._v2_has_unsupported_number_or_fact(text, self._PACKET)
                self.assertFalse(blocked, reasons)

    def test_altered_standalone_and_unrelated_numbers_still_rejected(self):
        for text, banned in (
            ("श्रीहरिकोटा से पीएसएलवी-सी३८ ने उड़ान भरी", "38"),
            ("श्रीहरिकोटा से PSLV-C38 ने उड़ान भरी", "38"),
            ("तीस सैटेलाइट और 37 लोग थे", "37"),
            ("तीस सैटेलाइट और ३७ लोग थे", "37"),
            ("17 फरवरी को लॉन्च हुआ", "17"),
            ("सत्रह फरवरी को लॉन्च हुआ", "सत्रह"),
            ("पीएसएलवी-सी३७ और 37 लोग", "37"),
        ):
            with self.subTest(text=text):
                blocked, reasons = llm._v2_has_unsupported_number_or_fact(text, self._PACKET)
                self.assertTrue(blocked, text)
                self.assertTrue(any(banned in reason for reason in reasons), reasons)



class Fix4QuantityAndHeadlineTests(unittest.TestCase):
    def test_unit_quantity_accepts_approved_bare_and_hindi_compound(self):
        packet = {
            "topic": "Statue of Unity",
            "allowed_quantities": ["182 metres"],
            "facts": [
                {"fact_id": "sou-height", "statement": "The Statue of Unity in Gujarat stands 182 metres tall.", "allowed_quantities": ["182 metres"]},
                {"fact_id": "sou-person", "statement": "It depicts Sardar Vallabhbhai Patel.", "allowed_quantities": []},
            ],
            "claims": [],
        }
        for ok in (
            "स्टैच्यू ऑफ यूनिटी की ऊंचाई 182 मीटर है।",
            "इस स्मारक की कुल ऊंचाई एक सौ बयासी मीटर है।",
        ):
            blocked, reasons = llm._v2_has_unsupported_number_or_fact(ok, packet)
            self.assertFalse(blocked, (ok, reasons))
        for bad, banned in (
            ("ऊंचाई सौ मीटर से ज्यादा है।", "100"),
            ("ऊंचाई एक सौ अस्सी मीटर है।", "180"),
            ("ऊंचाई 180 मीटर है।", "180"),
            ("ऊंचाई 182 किलोमीटर है।", "182"),
        ):
            blocked, reasons = llm._v2_has_unsupported_number_or_fact(bad, packet)
            self.assertTrue(blocked, bad)
            self.assertTrue(any(banned in r for r in reasons), (bad, reasons))

    def test_digit_quantity_does_not_bind_later_unit_across_words(self):
        packet = {
            "topic": "PSLV-C37",
            "allowed_quantities": ["104", "15", "2017"],
            "facts": [{"statement": "The PSLV-C37 mission carried 104 satellites on 15 February 2017.", "allowed_quantities": ["104", "15", "2017"]}],
            "claims": [],
        }
        text = "१०४ सैटेलाइट! साल २०१७ को पंद्रह फरवरी को श्रीहरिकोटा से लॉन्च हुआ।"
        blocked, reasons = llm._v2_has_unsupported_number_or_fact(text, packet)
        self.assertFalse(blocked, reasons)

    def test_headline_strips_dangling_trailing_postposition(self):
        packet = {
            "topic": "Konark Sun Temple's Stone Chariot",
            "allowed_quantities": ["13"],
            "source_excerpt": "",
            "facts": [
                {"fact_id": "konark-century", "statement": "Konark Sun Temple in Odisha was built in the 13th century.", "allowed_quantities": ["13"]},
                {"fact_id": "konark-chariot", "statement": "The temple is designed like a monumental stone chariot dedicated to the Sun.", "allowed_quantities": []},
            ],
            "claims": [],
        }
        script = "तेरहवीं सदी में बना यह मंदिर पत्थर का रथ है। कोणार्क का रथ सूर्य को समर्पित है।"
        out = llm.sanitize_hook_headline("तेरहवीं सदी का रथ के", packet, script_text=script)
        self.assertTrue(out)
        self.assertNotRegex(out, r"(?:का|की|के|में|से|को|पर|ने|और|या)[!?]?$")
        self.assertNotIn(" के!", out)

    def test_factual_payoff_without_sach_ya_jhooth_passes(self):
        scenes = [
            "एक रॉकेट ने एक उड़ान में बड़ा रिकॉर्ड बनाया",
            "पंद्रह फरवरी दो हज़ार सत्रह को श्रीहरिकोटा से उड़ान हुई",
            "उस एक उड़ान में १०४ पिंड अंतरिक्ष में छोड़े गए",
            "इतने पिंड एक साथ भेजना उस वक्त दुनिया का रिकॉर्ड था",
            "इस काम ने पूरी दुनिया का ध्यान अपनी तरफ खींचा",
            "भारत ने एक उड़ान में इतिहास रच दिया",
        ]
        script = " ".join(scenes)
        pkg = {
            "title": "रिकॉर्ड उड़ान #Shorts",
            "hook_headline": "१०४ पिंड रिकॉर्ड!",
            "hook_line": scenes[0],
            "script": script,
            "scenes": [
                {
                    "text": t,
                    "visual_prompt": "cinematic launch control room, real people, natural light, worried faces",
                    "claim_ids": ["pslv-count"],
                    "motion": "punch_in",
                    "sfx_cue": "boom",
                }
                for t in scenes
            ],
        }
        fp = {
            "topic": "PSLV-C37 Launched 104 Satellites in One Go",
            "allowed_quantities": ["15", "2017", "104"],
            "facts": [
                {"fact_id": "pslv-launch", "statement": "ISRO launched the PSLV-C37 mission on 15 February 2017 from Sriharikota.", "allowed_quantities": ["15", "2017"]},
                {"fact_id": "pslv-count", "statement": "The PSLV-C37 mission carried 104 satellites in a single launch.", "allowed_quantities": ["104"]},
                {"fact_id": "pslv-record", "statement": "The mission set a record at the time for the most satellites launched on one rocket.", "allowed_quantities": []},
            ],
            "claims": [
                {"claim_id": "pslv-launch", "statement": "ISRO launched the PSLV-C37 mission on 15 February 2017 from Sriharikota.", "allowed_quantities": ["15", "2017"]},
                {"claim_id": "pslv-count", "statement": "The PSLV-C37 mission carried 104 satellites in a single launch.", "allowed_quantities": ["104"]},
                {"claim_id": "pslv-record", "statement": "The mission set a record at the time for the most satellites launched on one rocket.", "allowed_quantities": []},
            ],
        }
        # No "सच या झूठ?" CTA: crisp factual payoff line should pass.
        failures = llm.v2_hard_failures(pkg, fp)
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()


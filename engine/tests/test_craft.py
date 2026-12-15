from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import captions
import llm
import media
import web_renderer as wr
from config import CFG, Config
from hindi import is_hindi, hindi_label
from PIL import Image


class CraftTests(unittest.TestCase):
    def test_roman_caption_uses_exact_spoken_hindi(self):
        scene={"text":"जंगल में खरगोश धीरे चल रहा था।", "caption":"jangal mein"}
        self.assertEqual(captions._caption_for_scene(scene), scene["text"])
        self.assertEqual(llm._clean_caption("jangal mein", scene["text"]), scene["text"])

    def test_non_hindi_speech_is_rejected_before_tts(self):
        for text in ("jangal mein sher tha", "जंगल में lion आया।", "这是故事"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                llm._apply_captions([{"text":text}])

    def test_exact_hindi_word_boundaries_survive(self):
        words=[{"word":"जंगल", "start":.11,"end":.32},{"word":"में", "start":.38,"end":.5}]
        chunks,_=captions._prepare_chunks(words,[{"text":"जंगल में"}],None,1)
        self.assertEqual(chunks[0][0]["start"], .11)

    def test_latin_asr_is_retimed_from_hindi_script(self):
        chunks,_=captions._prepare_chunks([{"word":"forest", "start":0,"end":1}], [{"text":"जंगल में खरगोश"}], [2],2)
        self.assertTrue(all(is_hindi(w["word"]) for c in chunks for w in c))

    def test_badges_use_hindi_numbers_and_no_latin(self):
        self.assertEqual(hindi_label("AGE 15"), "उम्र १५ वर्ष")
        self.assertEqual(hindi_label("660 TON"), "६६० टन")
        self.assertEqual(hindi_label("ASLI SACH"), "असली सच")

    def test_cast_identity_and_defeated_villain(self):
        hero={"id":"r","kind":"rabbit","role":"hero"}
        villain={"id":"l","kind":"lion","role":"villain"}
        scenes=[{"text":"शेर पानी में कूद गया।", "cast":[hero,villain], "defeated":["l"]},
                {"text":"खरगोश ने अपने साथियों के साथ खुशी मनाई।", "cast":[{**hero,"kind":"lion"},villain]}]
        llm.apply_craft_fields(scenes)
        self.assertEqual(scenes[1]["cast"], [hero])
        self.assertNotIn("lion", scenes[1]["visual_prompt"])

    def test_all_fallback_themes_have_hindi_captions(self):
        for theme in llm._ANIMATED_FALLBACK_THEMES:
            with patch.object(llm,"_pick_animated_theme",return_value=theme):
                result=llm.animated_fallback_package({"title":"नई कहानी"})
            self.assertEqual(len(result["scenes"]),10)
            self.assertTrue(all(is_hindi(s["text"]) and s["caption"]==s["text"] and is_hindi(s["badge"]) for s in result["scenes"]))

    def test_local_defaults_skip_network_even_with_keys(self):
        with patch.dict(os.environ, {"HORDE_ENABLED":"", "WEB_AI_BACKDROPS":""}):
            cfg=Config()
        self.assertFalse(cfg.horde_enabled)
        self.assertFalse(cfg.web_ai_backdrops)
        with patch.object(wr,"generate_scene_backdrop",side_effect=AssertionError("network")):
            self.assertEqual(wr._storybook_backgrounds([{"text":"एक कहानी"}],Path("unused"),cfg),{})

    def test_cf_credentials_and_first_provider(self):
        cfg=replace(CFG,cf_account_id="account-test",cf_api_token="token-test",horde_enabled=False)
        buf=io.BytesIO();Image.effect_noise((270,480),70).convert("RGB").save(buf,format="JPEG")
        response=Mock(status_code=200,headers={"content-type":"application/json"})
        response.json.return_value={"success":True,"result":{"image":base64.b64encode(buf.getvalue()).decode()}}
        media.reset_cf_circuit()
        with tempfile.TemporaryDirectory() as tmp, patch.object(media._HTTP,"post",return_value=response) as post:
            plate=media.generate_scene_backdrop("a paper stage",Path(tmp),0,cfg)
            self.assertTrue(plate and plate.is_file())
            self.assertEqual(post.call_count,1)
            self.assertIn("accounts/account-test/ai/run/@cf/black-forest-labs/flux-1-schnell",post.call_args.args[0])
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"],"Bearer token-test")

    def test_cf_concurrent_failure_opens_once_and_reset_rearms(self):
        cfg=replace(CFG,cf_account_id="account-test",cf_api_token="token-test")
        for status in (403,404,429):
            media.reset_cf_circuit()
            response=Mock(status_code=status,text="terminal")
            with patch.object(media._HTTP,"post",return_value=response) as post:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(lambda i:media._cf_scene_backdrop("x",Path("unused"),i,cfg,0,2),range(10)))
                self.assertEqual(post.call_count,1)
                media.reset_cf_circuit()
                media._cf_scene_backdrop("x",Path("unused"),11,cfg,0,2)
                self.assertEqual(post.call_count,2)
        media.reset_cf_circuit()


if __name__ == "__main__":
    unittest.main()

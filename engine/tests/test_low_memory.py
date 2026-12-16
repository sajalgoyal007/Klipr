from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm
import producer
import web_renderer as wr
from config import CFG, Config


class LowMemoryTests(unittest.TestCase):
    def test_config_forces_one_worker(self):
        with patch.dict(
            os.environ, {"LOW_MEMORY_MODE": "true", "WEB_RENDER_WORKERS": "4"}
        ):
            cfg = Config()
        self.assertTrue(cfg.low_memory_mode)
        self.assertEqual(cfg.web_render_workers, 1)

    def test_default_mode_keeps_configured_workers(self):
        with patch.dict(
            os.environ, {"LOW_MEMORY_MODE": "false", "WEB_RENDER_WORKERS": "3"}
        ):
            cfg = Config()
        self.assertFalse(cfg.low_memory_mode)
        self.assertEqual(cfg.web_render_workers, 3)

    def test_render_forces_low_memory_over_stale_env(self):
        with patch.dict(
            os.environ,
            {
                "RENDER": "true",
                "LOW_MEMORY_MODE": "false",
                "WEB_RENDER_WORKERS": "3",
            },
        ):
            cfg = Config()
        self.assertTrue(cfg.low_memory_mode)
        self.assertEqual(cfg.web_render_workers, 1)

    def test_browser_args_include_strict_low_memory_flags(self):
        cfg = replace(CFG, low_memory_mode=True, web_render_workers=4)
        args = wr._browser_args(cfg)
        for flag in (
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--no-zygote",
            "--renderer-process-limit=1",
            "--js-flags=--max-old-space-size=128",
        ):
            self.assertIn(flag, args)
        self.assertEqual(cfg.web_render_workers, 1)

        normal = wr._browser_args(replace(CFG, low_memory_mode=False))
        self.assertNotIn("--no-sandbox", normal)
        self.assertNotIn("--no-zygote", normal)
        self.assertNotIn("--renderer-process-limit=1", normal)
        self.assertNotIn("--js-flags=--max-old-space-size=128", normal)

    def test_capture_to_disk_closes_browser_and_playwright(self):
        events: list[str] = []

        class FakePage:
            def set_default_timeout(self, _timeout):
                pass

            def set_content(self, _html, wait_until=None):
                pass

            def add_style_tag(self, content=None):
                pass

            def evaluate(self, script, arg=None):
                if script == "typeof window.__kliprFrame === 'function'":
                    return True
                if "__kliprFrame" in script:
                    return [
                        base64.b64encode(bytes([index])).decode()
                        for index in arg["indices"]
                    ]
                return None

            def wait_for_timeout(self, _ms):
                pass

            def close(self):
                events.append("page.close")

        class FakeContext:
            def new_page(self):
                return FakePage()

            def close(self):
                events.append("context.close")

        class FakeBrowser:
            def new_context(self, **_kwargs):
                return FakeContext()

            def close(self):
                events.append("browser.close")

        class FakeChromium:
            def launch(self, **_kwargs):
                events.append("browser.launch")
                return FakeBrowser()

        class FakePlaywright:
            chromium = FakeChromium()

            def stop(self):
                events.append("playwright.stop")

        class FakePlaywrightManager:
            def start(self):
                events.append("playwright.start")
                return FakePlaywright()

        with tempfile.TemporaryDirectory() as tmp:
            frame_dir = Path(tmp) / "frames"
            with patch.object(
                wr, "_require_playwright",
                return_value=lambda: FakePlaywrightManager(),
            ), patch.object(
                wr.gc, "collect", side_effect=lambda: events.append("gc")
            ):
                written = wr._capture_frames_to_disk(
                    "html", {}, 30, 18, 82, 0.5, (540, 960), [], frame_dir
                )
            self.assertEqual(written, 30)
            self.assertEqual(
                sorted(path.name for path in frame_dir.glob("*.jpg")),
                [f"frame_{index:06d}.jpg" for index in range(30)],
            )

        self.assertIn("page.close", events)
        self.assertIn("context.close", events)
        self.assertIn("browser.close", events)
        self.assertIn("playwright.stop", events)
        self.assertLess(events.index("page.close"), events.index("context.close"))
        self.assertLess(events.index("context.close"), events.index("browser.close"))
        self.assertLess(events.index("browser.close"), events.index("playwright.stop"))
        gc_indexes = [index for index, event in enumerate(events) if event == "gc"]
        self.assertTrue(gc_indexes)
        self.assertTrue(
            any(index < events.index("playwright.stop") for index in gc_indexes)
        )

    def test_low_memory_render_stops_browser_before_ffmpeg(self):
        events: list[str] = []
        captured: dict[str, Path] = {}
        encoded: dict[str, list[str]] = {}
        cfg = replace(
            CFG,
            low_memory_mode=True,
            web_render_workers=4,
            animated_fade_tail=0.0,
        )
        scenes = [{"text": "एक छोटी कहानी।", "keywords": "story"}]
        words = [{"word": "कहानी", "start": 0.0, "end": 0.4}]

        class FakeProcess:
            def poll(self):
                return 0

            def kill(self):
                events.append("ffmpeg.kill")

            def wait(self):
                return 0

        def fake_capture(
            html,
            payload,
            frames,
            fps,
            quality,
            stage_scale,
            viewport,
            browser_args,
            frame_dir,
        ):
            events.append("capture")
            events.append("playwright.stop")
            self.assertEqual(fps, 18)
            self.assertEqual(quality, 82)
            self.assertEqual(viewport, (540, 960))
            captured["dir"] = frame_dir
            for index in range(min(3, frames)):
                (frame_dir / f"frame_{index:06d}.jpg").write_bytes(b"jpeg")
            return frames

        def fake_popen(command, **kwargs):
            events.append("ffmpeg.start")
            encoded["command"] = command
            (Path(kwargs["cwd"]) / command[-1]).write_bytes(b"x" * 20000)
            return FakeProcess()

        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "voice.mp3"
            destination = Path(tmp) / "clip.mp4"
            with patch.object(wr.shutil, "which", return_value="ffmpeg"), patch.object(
                wr, "probe_duration", return_value=2.0
            ), patch.object(wr, "build_ass"), patch.object(
                wr, "_to_wav", return_value=Path(tmp) / "voice.wav"
            ), patch.object(
                wr, "_read_amplitudes", return_value=[0.0] * 100
            ), patch.object(
                wr, "_ambient_bed", return_value=None
            ), patch.object(
                wr, "_load_backdrops", return_value={}
            ), patch.object(
                wr, "_storybook_backgrounds", return_value={}
            ), patch.object(
                wr, "_build_payload", return_value={"scenes": []}
            ), patch.object(
                wr, "_template_html", return_value="html"
            ), patch.object(
                wr, "_escape_filter_path", return_value="captions.ass"
            ), patch.object(
                wr, "_capture_frames_to_disk", side_effect=fake_capture
            ), patch.object(
                wr.gc, "collect", side_effect=lambda: events.append("gc")
            ), patch.object(
                wr.subprocess, "Popen", side_effect=fake_popen
            ):
                result = wr.render_web_story(
                    scenes, words, audio, destination, cfg,
                    video_mode="motion_graphics",
                )

            self.assertEqual(result, destination)
            self.assertFalse(captured["dir"].exists())

        self.assertLess(events.index("playwright.stop"), events.index("ffmpeg.start"))
        self.assertLess(events.index("gc"), events.index("ffmpeg.start"))
        self.assertNotIn("ffmpeg.kill", events)

        command = encoded["command"]
        self.assertEqual(command[command.index("-f") + 1], "image2")
        self.assertEqual(command[command.index("-threads") + 1], "1")
        self.assertEqual(command[command.index("-preset") + 1], "ultrafast")
        self.assertEqual(command[command.index("-crf") + 1], "24")
        self.assertIn(
            "rc-lookahead=8:sync-lookahead=0:bframes=0",
            command,
        )

    def test_llm_pacing_override_is_low_memory_only(self):
        self.assertEqual(llm._LOW_MEMORY_ANIMATED_WORDS, (62, 72))
        self.assertEqual(llm._LOW_MEMORY_MOTION_WORDS, (62, 72))
        low_note = llm._low_memory_pacing_note(
            replace(CFG, low_memory_mode=True), *llm._LOW_MEMORY_ANIMATED_WORDS
        )
        self.assertIn("7 or 8 scenes", low_note)
        self.assertIn("35–42 seconds", low_note)
        self.assertIn("650–750 frames", low_note)
        motion_note = llm._low_memory_pacing_note(
            replace(CFG, low_memory_mode=True), 80, 95, motion=True
        )
        self.assertIn("never exceed eight scenes", motion_note)
        self.assertEqual(
            llm._low_memory_pacing_note(
                replace(CFG, low_memory_mode=False), 85, 100
            ),
            "",
        )

    def test_producer_skips_whisper_in_low_memory(self):
        boundaries = [{"word": "बीस", "start": 0.0, "end": 0.4}]
        cfg = replace(CFG, low_memory_mode=True, web_render_workers=4)
        with patch(
            "producer.transcribe_words",
            side_effect=AssertionError("faster-whisper must not load"),
        ):
            words = producer._word_timings(Path("voice.wav"), boundaries, cfg)
        self.assertEqual(words, boundaries)
        self.assertIsNot(words, boundaries)

    def test_producer_uses_whisper_in_normal_mode(self):
        cfg = replace(CFG, low_memory_mode=False)
        with patch(
            "producer.transcribe_words",
            return_value=[{"word": "x", "start": 0.0, "end": 1.0}],
        ) as mocked:
            producer._word_timings(Path("voice.wav"), [], cfg)
        mocked.assert_called_once()


if __name__ == "__main__":
    unittest.main()

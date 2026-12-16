from __future__ import annotations

import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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

    def test_capture_streams_frames_without_buffering(self):
        seen: list[tuple[int, bytes]] = []

        def fake_shard(html, payload, indices, fps, quality, stage_scale, viewport,
                       browser_args, on_frame):
            for index in indices:
                on_frame(index, bytes([index]))
            return []

        with patch.object(wr, "_capture_shard", side_effect=fake_shard):
            captured = wr._capture_frames(
                "html", {}, 4, 20, 90, 0.5, (540, 960), 1, None,
                on_frame=lambda index, shot: seen.append((index, shot)),
            )
        self.assertEqual(captured, [])
        self.assertEqual(seen, [(0, b"\x00"), (1, b"\x01"), (2, b"\x02"), (3, b"\x03")])

    def test_browser_args_include_low_memory_flags(self):
        cfg = replace(CFG, low_memory_mode=True, web_render_workers=4)
        args = wr._browser_args(cfg)
        for flag in (
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--renderer-process-limit=1",
        ):
            self.assertIn(flag, args)
        self.assertEqual(cfg.web_render_workers, 1)

        normal = wr._browser_args(replace(CFG, low_memory_mode=False))
        self.assertNotIn("--no-sandbox", normal)
        self.assertNotIn("--renderer-process-limit=1", normal)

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

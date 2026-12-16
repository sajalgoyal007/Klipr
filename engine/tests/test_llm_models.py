from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import CFG
from llm import llm_endpoints

DEAD_MODELS = {
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    "gemini-3.5-flash-lite",
}


class LLMModelTests(unittest.TestCase):
    def test_groq_prioritizes_fast_models_and_drops_dead_ids(self):
        cfg = replace(
            CFG,
            llm_base_url="",
            llm_api_key="",
            groq_api_key="test-key",
            gemini_api_key="",
            groq_model="llama-3.3-70b-versatile",
            groq_models=("llama-3.1-8b-instant",),
        )
        models = [endpoint.model for endpoint in llm_endpoints(cfg) if endpoint.label == "groq"]
        self.assertEqual(models[:2], ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"])
        self.assertFalse(DEAD_MODELS.intersection(models))

    def test_gemini_replaces_retired_flash_lite(self):
        cfg = replace(
            CFG,
            llm_base_url="",
            llm_api_key="",
            groq_api_key="",
            gemini_api_key="test-key",
            gemini_model="gemini-3.5-flash-lite",
            gemini_models=(),
        )
        models = [endpoint.model for endpoint in llm_endpoints(cfg) if endpoint.label == "gemini"]
        self.assertEqual(models[0], "gemini-2.5-flash")
        self.assertFalse(DEAD_MODELS.intersection(models))

    def test_primary_dead_model_is_sanitized(self):
        cfg = replace(
            CFG,
            llm_base_url="https://example.invalid/v1",
            llm_api_key="test-key",
            groq_api_key="",
            gemini_api_key="",
            llm_model="llama-3.3-70b-versatile",
        )
        primary = next(endpoint for endpoint in llm_endpoints(cfg) if endpoint.label == "primary")
        self.assertEqual(primary.model, "openai/gpt-oss-120b")


if __name__ == "__main__":
    unittest.main()

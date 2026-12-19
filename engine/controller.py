"""QA Controller / Manager Agent.

Runs immediately after FFmpeg finishes and before a draft is allowed into the
approval queue or autopilot schedule.

Gates:
  • ffprobe confirms a real video + audio stream;
  • duration is between 12 s and 58 s (configurable);
  • file is non-trivial in size and the burned caption file is non-empty;
  • a fast LLM review scores hook + script at or above the configured threshold,
    judged with warm moral/devotional criteria for `animated_2d` and mystery
    retention criteria for `cinematic`.

A failed inspection creates a `rejected` draft (never scheduled/uploaded) and a
full audit row in `controller_logs`, so channel health is protected.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from config import CFG, Config
from db import Database
from llm import score_quality
from media import probe_media
from utils import truncate

log = logging.getLogger("klipr.controller")


class QAController:
    """Inspect one rendered Short and return a structured pass/fail verdict."""

    def __init__(self, db: Database, config: Config = CFG) -> None:
        self.db = db
        self.cfg = config
        self.client = db.client

    def review(
        self,
        video_path: Path,
        title: str,
        script: str,
        words: list[dict[str, Any]],
        caption_path: Path | None = None,
        niche: str = "general",
        video_mode: str = "cinematic",
        quality: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Inspect a rendered Short.

        ``quality`` lets the caller pass the script verdict that already ran
        *before* rendering. The script text cannot change during rendering, so
        re-scoring it here would only let a different LLM/seed flip a script
        that already passed (the `idea-189` bug: 85 pre-render → 45 post-render
        on identical text). When omitted, the script is scored here as before.
        """
        checks: dict[str, Any] = {
            "audio_ok": False,
            "captions_ok": False,
            "visuals_ok": False,
            "hook_strength": 0,
            "duration_ok": False,
            "size_ok": False,
        }
        failures: list[str] = []
        media: dict[str, Any] = {}

        try:
            media = probe_media(video_path, self.cfg)
        except Exception as exc:
            failures.append(f"ffprobe failed: {exc}")
            media = {}

        duration = float(media.get("duration") or 0.0)
        size = int(media.get("size") or (video_path.stat().st_size if video_path.exists() else 0))
        duration_ok = self.cfg.qa_min_duration <= duration <= self.cfg.qa_max_duration
        size_ok = size >= 50_000

        checks["audio_ok"] = bool(media.get("has_audio"))
        checks["visuals_ok"] = bool(
            media.get("has_video")
            and int(media.get("width") or 0) >= 720
            and int(media.get("height") or 0) >= 1280
            and int(media.get("height") or 0) > int(media.get("width") or 0)
        )
        checks["duration_ok"] = duration_ok
        checks["size_ok"] = size_ok

        caption_text = " ".join(
            str(word.get("word") or "").strip() for word in (words or [])
        ).strip()
        caption_file_ok = False
        if caption_path and caption_path.exists():
            try:
                caption_file_ok = (
                    caption_path.stat().st_size > 120
                    and "Dialogue:" in caption_path.read_text(encoding="utf-8", errors="replace")
                )
            except OSError:
                caption_file_ok = False
        checks["captions_ok"] = bool(len(caption_text.split()) >= 6 and caption_file_ok)

        if quality is None:
            quality = score_quality(
                title, script, niche=niche, config=self.cfg, video_mode=video_mode
            )
        else:
            log.info(
                "Reusing pre-render QA verdict %s/100 for unchanged script",
                int(quality.get("score") or 0),
            )
        checks["hook_strength"] = int(quality.get("hook_strength") or 0)
        quality_score = int(quality.get("score") or 0)

        if not checks["audio_ok"]:
            failures.append("missing audio stream")
        if not checks["visuals_ok"]:
            failures.append("missing/invalid vertical video stream")
        if not checks["duration_ok"]:
            failures.append(
                f"duration {duration:.1f}s outside {self.cfg.qa_min_duration}-"
                f"{self.cfg.qa_max_duration}s"
            )
        if not checks["size_ok"]:
            failures.append("file is empty or too small")
        if not checks["captions_ok"]:
            failures.append("captions are empty or missing")
        if quality_score < self.cfg.qa_min_score:
            failures.append(
                f"hook/script score {quality_score}/100 below {self.cfg.qa_min_score}"
            )

        passed = not failures
        reason = (
            f"Passed · {quality.get('reason') or 'all checks green'}"
            if passed
            else "Blocked: " + "; ".join(failures)
        )
        verdict = {
            "passed": passed,
            "quality_score": quality_score,
            "checks": checks,
            "reason": truncate(reason, 500),
            "quality_source": quality.get("source", "heuristic"),
            "duration": round(duration, 2),
            "size": size,
        }
        log.info(
            "QA %s · %s/100 · %s",
            "PASS" if passed else "BLOCK",
            quality_score,
            verdict["reason"],
        )
        return verdict

    def record(
        self,
        draft_id: int,
        verdict: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Persist the audit row and return it."""
        checks = dict(verdict.get("checks") or {})
        if metadata:
            checks["v2_metadata"] = metadata
        payload = {
            "draft_id": draft_id,
            "passed": bool(verdict.get("passed")),
            "quality_score": int(verdict.get("quality_score") or 0),
            "checks": checks,
            "reason": verdict.get("reason"),
        }
        if metadata:
            payload["metadata"] = metadata
        try:
            rows = self.client.table("controller_logs").insert(payload).execute().data
            return rows[0] if rows else None
        except Exception as exc:
            if metadata and "metadata" in str(exc).lower():
                payload.pop("metadata", None)
                rows = self.client.table("controller_logs").insert(payload).execute().data
                return rows[0] if rows else None
            log.warning(
                "Could not write controller_logs (%s). Run supabase/migration_v2.sql.",
                exc,
            )
            return None


__all__ = ["QAController"]

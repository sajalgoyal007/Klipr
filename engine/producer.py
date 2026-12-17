"""Producer — turns one viral idea into a finished, QA-gated Short.

Stages (all free):
  script (Groq/Gemini/Ollama or transcript fallback, guided by Central Brain)
    → edge-tts voiceover
    → faster-whisper word timestamps
    → Pexels portrait b-roll OR Pollinations turbo OR Wikimedia photos OR gradients
    → FFmpeg 1080x1920 render with fast cuts, kinetic motion, pop captions + music
    → QA Controller (ffprobe + captions + LLM hook/script score)
    → Supabase Storage upload only if QA passes
    → drafts row (waiting_ok in ask-first, scheduled in autopilot)
    → Central Brain remembers concept + hook

Run one idea manually:
  python producer.py --idea-id 12
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from animator import scene_durations
from brain import Brain, infer_niche, topic_hash
from captions import align_words
from config import CFG, Config
from controller import QAController
from db import Database, next_posting_slot
from llm import generate_package, score_quality
from media import (
    bytes_to_mb,
    download_binary,
    fetch_scene_visual,
    probe_duration,
    synthesize_voice,
    transcribe_words,
)
from render import render_video
from utils import setup_logging, truncate, utc_now
from web_renderer import render_web_story
from studio_jobs import progress

log = logging.getLogger("klipr.producer")


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def next_free_slot(db: Database, slots: list[str]) -> str:
    """Next configured slot that is not already occupied by another draft."""
    start = utc_now().replace(microsecond=0)
    taken = db.get_scheduled_times(
        (start - timedelta(days=1)).isoformat(),
        (start + timedelta(days=45)).isoformat(),
    )
    candidate = next_posting_slot(slots, start)
    for _ in range(200):
        if _parse_ts(candidate) not in taken:
            return candidate
        candidate = next_posting_slot(
            slots, _parse_ts(candidate).replace(second=0) + timedelta(minutes=1)
        )
    return candidate


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug or "short")[:48]


_VOICEOVER_SUFFIXES = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}


def _download_voiceover(url: str, workdir: Path) -> Path:
    """Download a user-uploaded katha voiceover into the render workspace."""
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix not in _VOICEOVER_SUFFIXES:
        suffix = ".mp3"
    destination = workdir / f"uploaded_voiceover{suffix}"
    download_binary(url, destination)
    if not destination.exists() or destination.stat().st_size < 1_000:
        raise RuntimeError("Uploaded voiceover is empty")
    return destination


def _resync_scenes_to_words(
    scenes: list[dict[str, Any]], words: list[dict[str, Any]], total_duration: float
) -> list[dict[str, Any]]:
    """Replace generated scene text with the uploaded audio's own words.

    The uploaded voiceover is the source of truth for captions, so every scene
    is repopulated from the Whisper words in its time window and all writer
    captions are cleared (the ASS builder will then use the real word timings).
    """
    if not scenes or not words:
        return scenes
    durations = scene_durations(scenes, total_duration)
    windows: list[tuple[float, float]] = []
    cursor = 0.0
    for duration in durations:
        windows.append((cursor, cursor + duration))
        cursor += duration
    if windows:
        windows[-1] = (windows[-1][0], max(windows[-1][1], total_duration))

    changed = False
    for scene, (start, end) in zip(scenes, windows):
        chunk = [
            word
            for word in words
            if start <= (float(word["start"]) + float(word["end"])) / 2 < end
        ]
        if not chunk:
            continue
        spoken = " ".join(str(word.get("word") or "").strip() for word in chunk).strip()
        if spoken:
            scene["text"] = spoken
            changed = True
    if changed:
        # Force the caption builder onto the real Whisper timings.
        for scene in scenes:
            scene["caption"] = ""
    return scenes


def _word_timings(
    audio_path: Path, boundaries: list[dict[str, Any]], config: Config
) -> list[dict[str, Any]]:
    """Return word timings without loading Whisper in low-memory containers."""
    if getattr(config, "low_memory_mode", False):
        log.info("Low-memory mode: using edge-tts word boundaries (skipping faster-whisper)")
        return list(boundaries or [])
    return transcribe_words(audio_path, boundaries, config)


class Producer:
    def __init__(self, db: Database | None = None, config: Config = CFG) -> None:
        self.cfg = config
        self.db = db or Database(config)
        self.brain = Brain(self.db)
        self.controller = QAController(self.db, config)

    def publish_existing(self, draft_id: int) -> dict[str, Any]:
        """Publish an archived cloud draft; uploader downloads video_url if local media is absent."""
        from uploader import publish_draft
        rows = self.db.client.table("drafts").select("*").eq("id", draft_id).limit(1).execute().data
        if not rows:
            raise LookupError("Draft not found")
        return publish_draft(self.db, rows[0])

    def run(self, idea_id: int) -> dict[str, Any] | None:
        idea = self.db.get_idea(idea_id)
        if not idea:
            log.error("Idea %s not found", idea_id)
            return None
        if idea["status"] == "completed":
            log.info("Idea %s already completed — skipping", idea_id)
            return None
        if idea.get("status") == "skipped":
            log.info("Idea %s was skipped by the scout — %s", idea_id, idea.get("skip_reason"))
            return None

        source_type = idea.get("source_type") or "youtube"
        niche = infer_niche(idea, self.db.get_channels())
        video_mode = self.cfg.resolve_video_mode(
            str(idea.get("video_mode") or self.db.get_settings().get("video_mode") or "")
        )
        context = self.brain.context_for(niche, title=idea["title"])
        if context.get("duplicate"):
            self.db.skip_idea(idea_id, "Duplicate topic")
            log.info("Idea %s duplicates a Brain memory — skipping", idea_id)
            return None

        job_id = os.getenv("KLIPR_JOB_ID") or uuid.uuid4().hex
        if not self.db.claim_idea(idea_id, job_id):
            log.info("Idea already claimed or daily capacity exhausted")
            return None
        workdir = Path(tempfile.mkdtemp(prefix=f"idea-{idea_id}-", dir=self._ensure_temp()))
        animated = video_mode == "animated_2d"
        motion = video_mode == "motion_graphics"
        web_mode = animated or motion
        mode_label = (
            "2D animated" if animated else "motion graphics" if motion else "dark cinematic"
        )
        log.info(
            "Producing idea %s · %s · %.2fx · %s · %s",
            idea_id, niche, float(idea.get("velocity_multiplier") or 0),
            mode_label,
            truncate(idea["title"], 70),
        )

        try:
            progress("scripting", idea_id=idea_id)
            # 1 — 4-act story + scene tags (Brain-guided) -----------------------
            package = generate_package(
                idea, niche=niche, config=self.cfg, brain_context=context,
                video_mode=video_mode,
            )
            scenes: list[dict[str, Any]] = package["scenes"]
            script: str = package["script"]
            if len(script.split()) < 40:
                raise RuntimeError("Generated story is too short to render")

            # 1b — script QA gate BEFORE TTS and frames. A weak hook/logic flaw
            # used to surface only after 1,500 frames (~12 min) were rendered;
            # now it costs one extra LLM call (or nothing when the score passes).
            quality = score_quality(
                package["title"], script, niche=niche,
                config=self.cfg, video_mode=video_mode,
            )
            if int(quality.get("score") or 0) < self.cfg.qa_min_score:
                log.warning(
                    "Pre-render QA %s/100 below %s session minimum — rewriting once: %s",
                    quality.get("score"), self.cfg.qa_min_score, quality.get("reason"),
                )
                try:
                    rewritten = generate_package(
                        idea, niche=niche, config=self.cfg, brain_context=context,
                        video_mode=video_mode,
                        feedback=str(quality.get("reason") or "fix the story logic"),
                    )
                    new_script = str(rewritten.get("script") or "")
                    if (
                        len(new_script.split()) >= 40
                        and rewritten.get("scenes")
                    ):
                        package = rewritten
                        scenes = package["scenes"]
                        script = new_script
                        quality = score_quality(
                            package["title"], script, niche=niche,
                            config=self.cfg, video_mode=video_mode,
                        )
                        log.info(
                            "Pre-render QA after rewrite %s/100 · %s",
                            quality.get("score"), quality.get("reason"),
                        )
                    else:
                        log.warning(
                            "Rewrite returned a too-short story — keeping the first draft"
                        )
                except Exception as exc:
                    log.warning(
                        "Pre-render rewrite failed (%s) — keeping the first draft", exc
                    )
                if int(quality.get("score") or 0) < self.cfg.qa_min_score:
                    log.warning(
                        "Script still %s/100 after one rewrite — rendering anyway "
                        "(final controller review will decide)",
                        quality.get("score"),
                    )
            else:
                log.info(
                    "Pre-render QA %s/100 passed — %s",
                    quality.get("score"), quality.get("reason"),
                )

            concept_hash = topic_hash(package["title"], niche)

            # 2 — voiceover ----------------------------------------------------
            voiceover_url = str(idea.get("voiceover_url") or "").strip()
            uploaded_audio: Path | None = None
            if animated and voiceover_url:
                try:
                    uploaded_audio = _download_voiceover(voiceover_url, workdir)
                    log.info("Using uploaded katha voiceover: %s", voiceover_url)
                except Exception as exc:
                    log.warning(
                        "Could not use the uploaded voiceover (%s) — using TTS", exc
                    )

            if uploaded_audio is not None:
                audio_path = uploaded_audio
                boundaries: list[dict[str, Any]] = []
            else:
                rate, pitch = self.cfg.prosody_for_mode(video_mode)
                audio_path, boundaries = synthesize_voice(
                    script,
                    workdir / ("voice.wav" if animated else "voice.mp3"),
                    self.cfg,
                    voice=self.cfg.voice_for_mode(video_mode),
                    rate=rate,
                    pitch=pitch,
                    expressive=animated,
                    scenes=scenes if animated else None,
                )

            # 3 — word-level timings ------------------------------------------
            words = _word_timings(audio_path, boundaries, self.cfg)
            audio_duration = probe_duration(audio_path, self.cfg)
            if uploaded_audio is not None:
                transcript = " ".join(
                    str(word.get("word") or "").strip() for word in words
                ).strip()
                if len(transcript.split()) >= 20:
                    script = transcript
                    scenes = _resync_scenes_to_words(scenes, words, audio_duration)
                    package["scenes"] = scenes
                    package["script"] = script
                    log.info(
                        "Uploaded voiceover aligned · %.1fs · %s words · %s scenes",
                        audio_duration, len(transcript.split()), len(scenes),
                    )
                else:
                    log.warning(
                        "Uploaded voiceover transcript is sparse — keeping the "
                        "generated script for captions"
                    )
                    words = align_words(script, words, audio_duration)
            else:
                words = align_words(script, words, audio_duration)
            if not words:
                raise RuntimeError("Could not produce word timings for captions")
            first_hook = str(scenes[0].get("text") or "") if scenes else ""
            log.info("Voiceover %.1fs · %s words", audio_duration, len(words))

            progress("rendering", idea_id=idea_id)
            if web_mode:
                # 4a — headless Chromium engine: illustrated vector katha or
                # motion-graphics cards, piped straight into FFmpeg.
                captions_path = workdir / "captions.ass"
                reel = render_web_story(
                    scenes,
                    words,
                    audio_path,
                    workdir / "reel.mp4",
                    self.cfg,
                    captions_path=captions_path,
                    video_mode=video_mode,
                )
            else:
                # 4b — scene plates: Pexels → Pollinations → Wikimedia → gradient
                if not self.cfg.pexels_api_key:
                    log.info("PEXELS_API_KEY missing — using Pollinations/Wikimedia scene plates")
                clip_paths: list[Path | None] = []
                used_urls: set[str] = set()
                for index, scene in enumerate(scenes):
                    clip_paths.append(
                        fetch_scene_visual(
                            scene.get("keywords") or "abstract motion",
                            workdir,
                            index,
                            config=self.cfg,
                            image_prompt=scene.get("image_prompt"),
                            used_urls=used_urls,
                        )
                    )
                    time.sleep(0.25)
                found = sum(1 for clip in clip_paths if clip)
                log.info(
                    "Scene plates: %s/%s downloaded (gradients for the rest)",
                    found, len(scenes),
                )

                # 5 — render ---------------------------------------------------
                reel = render_video(
                    scenes, words, audio_path, clip_paths, workdir / "reel.mp4", self.cfg
                )

            progress("quality_check", idea_id=idea_id)
            # 6 — QA Controller: runs BEFORE any draft is queued ----------------
            # Reuse the pre-render script verdict: rendering does not change the
            # script, so re-judging it here just lets a second LLM contradict a
            # script that already passed (idea-189: 85 → 45 on identical text).
            verdict = self.controller.review(
                reel,
                title=package["title"],
                script=script,
                words=words,
                caption_path=workdir / "captions.ass",
                niche=niche,
                video_mode=video_mode,
                quality=quality,
            )

            settings = self.db.get_settings()
            autopilot = settings.get("mode") == "autopilot"
            slots = settings.get("posting_slots") or ["10:00"]

            # Persist every finished render, including rejected previews; QA
            # still controls publishing eligibility, not storage durability.
            progress("storing", idea_id=idea_id)
            object_path = f"idea-{idea_id}/{uuid.uuid4().hex}.mp4"
            video_url = self.db.upload_video(reel, object_path)
            if not video_url:
                raise RuntimeError("Supabase Storage upload returned no URL")

            if not verdict["passed"]:
                # Block upload and schedule. Keep a rejected draft so the human
                # can see exactly why the Manager Agent stopped it.
                draft = self.db.create_draft(
                    {
                        "idea_id": idea_id,
                        "title": package["title"],
                        "description": package["description"],
                        "tags": package["tags"],
                        "script": script,
                        "video_url": video_url,
                        "status": "rejected",
                        "scheduled_for": None,
                        "video_mode": video_mode,
                    }
                )
                self.controller.record(draft["id"], verdict)
                self.db.set_idea_status(idea_id, "completed")
                log.warning(
                    "Draft %s blocked by QA · %s/100 · %s",
                    draft["id"], verdict["quality_score"], verdict["reason"],
                )
                self.cfg.output_dir.mkdir(parents=True, exist_ok=True)
                archive = self.cfg.output_dir / f"idea-{idea_id}-rejected.mp4"
                shutil.copy2(reel, archive)
                return {**draft, "mp4_path": str(archive.resolve())}

            # 7 — archive + upload only after QA passes -------------------------
            self.cfg.output_dir.mkdir(parents=True, exist_ok=True)
            archive = self.cfg.output_dir / f"idea-{idea_id}-{_safe_slug(package['title'])}.mp4"
            shutil.copy2(reel, archive)
            log.info("Local archive: %s (%.1f MB)", archive, bytes_to_mb(reel.stat().st_size))

            # 8 — create the approved/scheduled draft ---------------------------
            scheduled_for = next_free_slot(self.db, slots) if autopilot else None
            draft = self.db.create_draft(
                {
                    "idea_id": idea_id,
                    "title": package["title"],
                    "description": package["description"],
                    "tags": package["tags"],
                    "script": script,
                    "video_url": video_url,
                    "status": "scheduled" if autopilot else "waiting_ok",
                    "scheduled_for": scheduled_for,
                    "video_mode": video_mode,
                }
            )
            self.controller.record(draft["id"], verdict)
            self.brain.remember(
                niche,
                package["title"],
                first_hook,
                source_type=source_type,
                performance_score=int(verdict.get("quality_score") or 0),
                topic_hash_value=concept_hash,
            )
            self.brain.update_performance(
                concept_hash, int(verdict.get("quality_score") or 0)
            )
            self.db.set_idea_status(idea_id, "completed")
            log.info(
                "Draft %s ready (%s%s) · QA %s/100",
                draft["id"],
                "autopilot" if autopilot else "ask-first",
                f" · {scheduled_for}" if scheduled_for else "",
                verdict["quality_score"],
            )
            return {**draft, "mp4_path": str(archive.resolve())}

        except Exception:
            log.exception("Production failed for idea %s", idea_id)
            self.db.set_idea_status(idea_id, "skipped")
            raise
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _ensure_temp(self) -> Path:
        self.cfg.temp_dir.mkdir(parents=True, exist_ok=True)
        return self.cfg.temp_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Render one viral idea into a Short.")
    parser.add_argument("--idea-id", type=int, required=True)
    args = parser.parse_args()

    setup_logging(CFG.log_level)
    try:
        Producer().run(args.idea_id)
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

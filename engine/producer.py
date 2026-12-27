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
import json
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
from cloud_scout import (
    enrich_fact_packet,
    hook_terms,
    load_story_bank,
    missing_hook_terms,
    retrieve_fact_packet,
)
from config import CFG, Config
from controller import QAController
from db import Database, next_posting_slot
from llm import (
    V2_REVIEWER_MODEL,
    V2_WRITER_MODEL,
    _curated_three_fact_packet,
    generate_package,
    generate_v2_package,
    last_groq_headers,
    score_quality,
    score_v2_quality,
    v2_hard_failures,
)
from media import (
    bytes_to_mb,
    download_binary,
    fetch_scene_visual,
    probe_duration,
    synthesize_voice,
    transcribe_words,
)
from quota import (
    choose_visual_profile,
    daily_remaining_neurons,
    record_quota_ledger,
)
from render import render_video
from stage_cache import workspace_cache
from utils import setup_logging, truncate, utc_now
from web_renderer import render_web_story
from studio_jobs import progress
from v2_audio import align_words_v2_detailed, build_audio_mix, synthesize_v2_voice
from v2_renderer import checkpoint, render_v2_video
from v2_visuals import generate_scene_images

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


def _v2_story_entry(idea: dict[str, Any]) -> dict[str, Any] | None:
    """Find the curated bank entry for an idea, allowing suffixed source ids."""
    source_id = re.sub(
        r"[^a-z0-9]+", "-", str(idea.get("source_video_id") or "").lower()
    ).strip("-")
    title_key = re.sub(r"[^a-z0-9]+", "", str(idea.get("title") or "").lower())
    for entry in load_story_bank():
        entry_id = re.sub(
            r"[^a-z0-9]+", "-", str(entry.get("id") or "").lower()
        ).strip("-")
        if entry_id and (
            source_id == entry_id
            or source_id.startswith(entry_id + "-fresh-")
        ):
            return entry
        entry_title = re.sub(
            r"[^a-z0-9]+", "", str(entry.get("title") or "").lower()
        )
        if title_key and entry_title and title_key == entry_title:
            return entry
    return None


def _blocking_missing_hook_terms(
    terms: list[str], packet: dict[str, Any], strict: bool
) -> list[str]:
    """Require every selected hook term, not just the story's subject name."""
    return missing_hook_terms(terms, packet)


def _v2_qa_gate_passed(
    qa: dict[str, Any], package: dict[str, Any], fact_packet: dict[str, Any]
) -> bool:
    """QA gate: strict on grounding, >=75/100 when grounded 25/25 and clean.

    Curated 3-fact story-bank packets accept 60-79 with a non-blocking warning
    (weak conflict/payoff) while grounding <20, unsupported numbers/facts and
    deterministic hard failures remain non-negotiable.
    """
    score = int(qa.get("score") or 0)
    grounding = int(qa.get("grounding") or 0)
    has_unsupported = bool(qa.get("has_unsupported_number_or_fact"))
    hard = v2_hard_failures(package, fact_packet)
    if _curated_three_fact_packet(fact_packet):
        min_score = V2_CURATED_THREE_FACT_MIN_SCORE
    else:
        min_score = 75 if grounding == 25 and not has_unsupported and not hard else 80
    return (
        bool(qa.get("passed"))
        and score >= min_score
        and grounding >= 20
        and not has_unsupported
        and not hard
    )


def _v2_fact_packet(idea: dict[str, Any]) -> dict[str, Any]:
    """Return an approved fact packet, fetching the source text if necessary."""
    metadata = idea.get("metadata") if isinstance(idea.get("metadata"), dict) else {}
    packet = (
        metadata.get("fact_packet")
        or idea.get("fact_packet")
        or {}
    )
    if not isinstance(packet, dict):
        packet = {}
    curated_facts = [
        fact for fact in (metadata.get("facts") or idea.get("facts") or [])
        if isinstance(fact, dict) and fact.get("statement")
    ]
    source_url = (
        metadata.get("source_url")
        or packet.get("source_url")
        or idea.get("source_url")
    )
    # Fail fast: no curated facts and no source to retrieve means this story
    # cannot be evidenced — move to the next queued idea without retries.
    if not packet.get("facts") and not curated_facts and not source_url:
        raise RuntimeError("V2 requires a non-empty fact_packet or curated facts with a source_url")
    if not packet.get("facts") or not packet.get("source_excerpt"):
        packet = retrieve_fact_packet({**idea, **metadata, "source_url": source_url})
    if not isinstance(packet, dict) or not packet.get("facts") or not packet.get("source_excerpt"):
        raise RuntimeError("V2 requires a retrieved fact packet before scriptwriting")
    # The live pre-v10 schema stores story-bank rows with source_type="news".
    # Always fold the curated, sourced facts back in so the writer can cite the
    # bullock-cart test instead of inventing a reason for it.
    entry = _v2_story_entry(idea)
    if entry:
        curated = retrieve_fact_packet(entry)
        curated_facts = [
            fact for fact in (curated.get("facts") or [])
            if isinstance(fact, dict) and fact.get("statement")
        ]
        known = {
            str(fact.get("fact_id") or "")
            for fact in (packet.get("facts") or [])
            if isinstance(fact, dict)
        }
        for fact in curated_facts:
            if str(fact.get("fact_id") or "") not in known:
                packet.setdefault("facts", []).append(fact)
                known.add(str(fact.get("fact_id") or ""))
        packet["claims"] = list(packet.get("facts") or [])
        extra = " ".join(
            str(fact.get("statement") or "") for fact in curated_facts
        ).strip()
        if extra and extra not in str(packet.get("source_excerpt") or ""):
            packet["source_excerpt"] = (
                str(packet.get("source_excerpt") or "") + "\n" + extra
            ).strip()
        if curated.get("hook_terms"):
            packet["hook_terms"] = list(curated["hook_terms"])

    sources = [
        fact.get("source_url")
        for fact in packet.get("facts", [])
        if isinstance(fact, dict) and fact.get("source_url")
    ]
    for url in (packet.get("source_urls") or []):
        if url and url not in sources:
            sources.append(url)
    packet["source_urls"] = list(dict.fromkeys(str(url) for url in sources))
    packet["curated_three_fact"] = bool(entry and len(packet.get("facts") or []) == 3)
    return packet


def _v2_metadata(
    idea: dict[str, Any],
    package: dict[str, Any],
    fact_packet: dict[str, Any],
    qa: dict[str, Any],
    voice: dict[str, Any],
    visuals_summary: str,
    render_stats: dict[str, Any],
    alignment_mode: str = "",
    *,
    auto_publish_v2: bool = False,
) -> dict[str, Any]:
    """Build the provenance block persisted on drafts and controller logs."""
    facts: list[dict[str, Any]] = []
    for fact in fact_packet.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        facts.append({
            "fact_id": fact.get("fact_id"),
            "statement": fact.get("statement"),
            "allowed_quantities": fact.get("allowed_quantities"),
            "source_url": fact.get("source_url"),
        })
    source_urls = fact_packet.get("source_urls") or [
        fact["source_url"] for fact in facts if fact.get("source_url")
    ]
    breakdown = qa.get("breakdown") if isinstance(qa.get("breakdown"), dict) else {}
    return {
        "pipeline": "cinematic_story",
        "hook_headline": str(package.get("hook_headline") or ""),
        "writer_model": str(package.get("writer_model") or V2_WRITER_MODEL),
        "reviewer_model": str(qa.get("reviewer_model") or V2_REVIEWER_MODEL),
        "qa_mode": str(qa.get("qa_mode") or "strict_independent_review"),
        "qa_score": int(qa.get("score") or 0),
        "qa_status": str(qa.get("status") or ""),
        "qa_breakdown": breakdown,
        "qa_reason": str(qa.get("reason") or ""),
        "qa_warnings": [str(x) for x in (qa.get("qa_warnings") or []) if str(x).strip()],
        "qa_hard_failures": [str(x) for x in (qa.get("hard_failures") or []) if str(x).strip()],
        "has_unsupported_number_or_fact": qa.get("has_unsupported_number_or_fact") is True,
        "fact_packet": {
            "topic": fact_packet.get("topic") or idea.get("title"),
            "kind": fact_packet.get("kind") or idea.get("kind") or "documented",
            "source_urls": list(dict.fromkeys([str(url) for url in source_urls])),
            "retrieved_at": fact_packet.get("retrieved_at"),
            "facts": facts,
        },
        "source_urls": list(dict.fromkeys([str(url) for url in source_urls])),
        "tts_engine": voice.get("engine"),
        "tts_model": voice.get("model"),
        "voice_warnings": [str(x) for x in (voice.get("voice_warnings") or []) if str(x).strip()],
        "voice_acoustics": voice.get("voice_acoustics") or {},
        "number_math_overlay": str(package.get("number_math_overlay") or ""),
        "curated_three_fact": _curated_three_fact_packet(fact_packet),
        "final_shot_repaired": str(package.get("final_shot_repaired") or ""),
        "tts_runtime": str(
            voice.get("voice_runtime")
            or f"{voice.get('engine') or ''}:{voice.get('model') or ''}"
        ),
        "voice_f0_note": str(voice.get("voice_f0_note") or ""),
        "alignment_mode": str(alignment_mode or ""),
        "image_engine": visuals_summary,
        "clip_count": int(render_stats.get("clips") or 0),
        "duration_seconds": float(render_stats.get("duration") or 0),
        "video_duration": render_stats.get("video_duration"),
        "vo_duration": render_stats.get("vo_duration"),
        "file_size_bytes": int(render_stats.get("size") or 0),
        "review_required": not auto_publish_v2,
        "auto_publish": auto_publish_v2,
    }


V2_HARD_QA_MIN_SCORE = 80
V2_GROUNDED_QA_MIN_SCORE = 75
V2_CURATED_THREE_FACT_MIN_SCORE = 60
V2_AUTO_PUBLISH_MIN_SCORE = 75
V2_AUTO_PUBLISH_PAYOFF_MIN = 9
V2_MIN_DURATION_SECONDS = 12
V2_MAX_DURATION_SECONDS = 58
_V2_CONTROLLER_CHECKS = (
    "audio_ok", "captions_ok", "visuals_ok", "duration_ok", "size_ok",
)


def _v2_payoff_verified(metadata: dict[str, Any], breakdown: dict[str, Any]) -> bool:
    """Confirm an explicit payoff pass on low-score curated scripts."""
    if metadata.get("payoff_check_passed") is True:
        return True
    try:
        return int(breakdown.get("payoff") or 0) >= V2_AUTO_PUBLISH_PAYOFF_MIN
    except (TypeError, ValueError):
        return False


def v2_hard_qa_verified(metadata: dict[str, Any]) -> bool:
    """Confirm strict V2 QA + core media controller verdict on a stored draft.

    Non-blocking ``qa_warnings`` (e.g. "weak incident", "75/100 grounded
    allowance") and optional/non-critical controller check keys never gate
    auto-publish. Hard failures, unsupported facts/numbers and failed core
    media checks always do. Curated 60-79 drafts still render into review
    drafts, but auto-publish requires >=75 or an explicit payoff pass.
    """
    metadata = metadata if isinstance(metadata, dict) else {}
    checks = metadata.get("controller_checks")
    checks = checks if isinstance(checks, dict) else {}
    breakdown = metadata.get("qa_breakdown")
    breakdown = breakdown if isinstance(breakdown, dict) else {}
    score = int(metadata.get("qa_score") or 0)
    grounding = int(breakdown.get("factual_grounding") or 0)
    if metadata.get("curated_three_fact") is True and grounding >= 20:
        # _v2_qa_gate_passed still accepts 60-79 for review rendering; holding
        # low-payoff scripts here prevents posting a cliffhanger with no answer.
        # Auto-publish requires a real score floor AND an explicit payoff pass.
        auto_publish_ok = score >= V2_AUTO_PUBLISH_MIN_SCORE and _v2_payoff_verified(metadata, breakdown)
        min_score = V2_CURATED_THREE_FACT_MIN_SCORE if auto_publish_ok else max(V2_HARD_QA_MIN_SCORE, score + 1)
    else:
        min_score = (
            V2_GROUNDED_QA_MIN_SCORE
            if grounding == 25 and score >= V2_GROUNDED_QA_MIN_SCORE
            else V2_HARD_QA_MIN_SCORE
        )
    hard_failures = (
        metadata.get("qa_hard_failures")
        or metadata.get("hard_failures")
        or metadata.get("qa_reason_hard_failures")
        or []
    )
    return (
        str(metadata.get("qa_status") or "").lower() == "passed"
        and score >= min_score
        and (metadata.get("curated_three_fact") is not True or grounding >= 20)
        and metadata.get("has_unsupported_number_or_fact") is not True
        and not hard_failures
        and all(checks.get(key) is True for key in _V2_CONTROLLER_CHECKS)
    )


def v2_duration_verified(metadata: dict[str, Any]) -> bool:
    """Confirm rendered duration is in Short range and covers the full voiceover."""
    metadata = metadata if isinstance(metadata, dict) else {}
    try:
        duration = float(metadata.get("duration_seconds") or 0)
        vo_duration = metadata.get("vo_duration")
        video_duration = metadata.get("video_duration")
        file_size = metadata.get("file_size_bytes")
        if not V2_MIN_DURATION_SECONDS <= duration <= V2_MAX_DURATION_SECONDS:
            return False
        if file_size is not None and int(file_size) <= 0:
            return False
        if vo_duration is not None and duration + 0.05 < float(vo_duration):
            return False
        if video_duration is not None:
            rendered = float(video_duration)
            if abs(rendered - duration) > 1.0:
                return False
            if vo_duration is not None and rendered + 0.05 < float(vo_duration):
                return False
    except (TypeError, ValueError):
        return False
    return True


def v2_auto_publish_ready(
    metadata: dict[str, Any],
    idea: dict[str, Any],
    db: Any,
    settings: dict[str, Any],
) -> tuple[bool, str]:
    """All hard safety + dedup + quota gates for zero-review V2 auto-publish."""
    if settings.get("v2_auto_publish") is not True:
        return False, "v2_auto_publish=false (review mode)"
    if not v2_hard_qa_verified(metadata):
        return False, "v2_hard_qa_not_verified"
    if not v2_duration_verified(metadata):
        return False, "v2_duration_unverified"
    try:
        idea_id = int(idea.get("id") or 0) or None
        if db.is_posted_topic(idea, exclude_idea_id=idea_id):
            return False, "duplicate_topic_already_posted"
    except Exception as exc:
        log.warning("V2 auto-publish dedup unavailable, holding review: %s", exc)
        return False, "dedup_unavailable"
    try:
        if int(db.count_drafts_today()) > int(db.daily_limit()):
            return False, "daily_quota_reached"
    except Exception as exc:
        log.warning("V2 auto-publish quota unavailable, holding review: %s", exc)
        return False, "quota_unavailable"
    return True, ""


def _v2_controller_quality(qa: dict[str, Any]) -> dict[str, Any]:
    """Translate the strict V2 QA verdict into the controller's quality shape."""
    breakdown = qa.get("breakdown") if isinstance(qa.get("breakdown"), dict) else {}
    hook = int(breakdown.get("hook") or 0)
    return {
        "score": int(qa.get("score") or 0),
        "hook_strength": min(100, int(round(hook / 15 * 100))) if hook else 0,
        "reason": str(qa.get("reason") or "strict V2 QA"),
        "source": f"v2_strict_qa:{qa.get('reviewer_model') or V2_REVIEWER_MODEL}",
    }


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
        from api_server import _is_v2_draft, _is_review_only, _v2_publish_eligibility
        draft = rows[0]
        if _is_v2_draft(draft) or _is_review_only(draft):
            idea = self.db.get_idea(draft.get("idea_id")) or {}
            eligible, reason = _v2_publish_eligibility(
                draft, idea, self.db.get_settings(), self.db
            )
            if not eligible:
                return {"published": False, "reason": reason}
            return publish_draft(self.db, draft, allow_v2=True)
        return publish_draft(self.db, draft)

    def _skip_v2(self, idea_id: int, reason: str) -> None:
        """Stop an unsafe V2 idea before any media work starts."""
        self.db.skip_idea(idea_id, reason)
        log.warning("V2 idea %s skipped before rendering: %s", idea_id, reason)
        return None

    def _run_v2(
        self,
        idea: dict[str, Any],
        idea_id: int,
        niche: str,
        context: dict[str, Any],
        workdir: Path,
    ) -> dict[str, Any] | None:
        """Cinematic-story pipeline: evidence → writer → hard QA → media → review draft."""
        progress("scripting", idea_id=idea_id)
        try:
            fact_packet = _v2_fact_packet(idea)
        except Exception as exc:
            return self._skip_v2(idea_id, f"V2 fact packet unavailable: {exc}")

        # Angle-vs-evidence gate: never spend three writer/reviewer calls when the
        # title's core hook nouns are absent from the approved facts. Curated bank
        # terms are strict; generic titles only need at least one grounded noun.
        entry = _v2_story_entry(idea)
        gate_entry = {
            **(entry or {}),
            "title": str(idea.get("title") or (entry or {}).get("title") or ""),
        }
        terms = hook_terms(gate_entry, str(idea.get("title") or ""))
        strict = bool((entry or {}).get("hook_terms"))
        missing = _blocking_missing_hook_terms(terms, fact_packet, strict)
        if missing:
            log.warning(
                "V2 evidence gate: missing hook facts %s for idea %s; enriching once",
                missing, idea_id,
            )
            checkpoint("evidence_gate_enrich", idea_id=idea_id, hook_terms=terms, missing=missing)
            enriched = enrich_fact_packet(gate_entry, fact_packet)
            missing = _blocking_missing_hook_terms(terms, enriched, strict)
            if missing:
                checkpoint("evidence_gate_fail", idea_id=idea_id, hook_terms=terms, missing=missing)
                return self._skip_v2(
                    idea_id,
                    "evidence_missing_hook_fact: " + ", ".join(str(term) for term in missing),
                )
            fact_packet = enriched
        checkpoint("evidence_gate_pass", idea_id=idea_id, hook_terms=terms, missing=[])

        package: dict[str, Any] | None = None
        qa: dict[str, Any] | None = None
        feedback: str | None = None
        best_package: dict[str, Any] | None = None
        best_qa: dict[str, Any] | None = None
        best_score = -1
        best_grounding = -1
        qa_repairs_used = 0
        max_qa_repairs = 2  # unsupported factual claims allow at most one repair
        structural_retries = 0
        while True:  # structural retries are separate from QA-repair attempts
            try:
                package = generate_v2_package(
                    idea,
                    fact_packet,
                    niche=niche,
                    config=self.cfg,
                    brain_context=context,
                    feedback=feedback,
                    previous_package=package,
                )
            except Exception as exc:
                if structural_retries < 2:
                    structural_retries += 1
                    feedback = (
                        "The previous script failed structural validation. "
                        f"Rewrite it correctly from the approved facts. ({exc})"
                    )
                    log.warning("V2 package invalid structural retry %s/2 (%s)", structural_retries, exc)
                    continue
                return self._skip_v2(idea_id, f"V2 writer failed: {exc}")

            try:
                qa = score_v2_quality(package, fact_packet, self.cfg)
            except Exception as exc:
                return self._skip_v2(idea_id, f"V2 reviewer failed: {exc}")

            if str(qa.get("status") or "") == "qa_pending":
                return self._skip_v2(
                    idea_id, "qa_pending: approved QA reviewers unavailable; no fallback used"
                )

            hard = v2_hard_failures(package, fact_packet)
            score = int(qa.get("score") or 0)
            grounding = int(qa.get("grounding") or 0)
            has_unsupported = bool(qa.get("has_unsupported_number_or_fact"))
            if has_unsupported:
                # Never loop-burn writer/reviewer calls on unsupported claims.
                max_qa_repairs = 1
            qa_warnings = [str(x) for x in (qa.get("qa_warnings") or []) if str(x).strip()]
            passed = _v2_qa_gate_passed(qa, package, fact_packet)

            # Track best valid attempt across original + repairs (never regress).
            is_valid_candidate = isinstance(package, dict) and not hard
            if is_valid_candidate and (score > best_score or (score == best_score and grounding > best_grounding)):
                best_package = package
                best_qa = qa
                best_score = score
                best_grounding = grounding

            if passed:
                if qa_warnings:
                    log.warning("V2 QA passed with non-blocking warnings: %s", truncate("; ".join(qa_warnings), 400))
                break

            issues = qa.get("issues") if isinstance(qa.get("issues"), list) else []
            failing_lines: list[str] = []
            for idx, scene in enumerate(package.get("scenes") or [], start=1):
                if not isinstance(scene, dict):
                    continue
                text = str(scene.get("text") or "").strip()
                line_flags = []
                for hf in hard:
                    if f"scene {idx}" in str(hf).lower() or "unsupported" in str(hf).lower() or "banned" in str(hf).lower() or "gender" in str(hf).lower():
                        line_flags.append(str(hf))
                if line_flags:
                    failing_lines.append(f"Line {idx}: \"{text}\" :: {' | '.join(line_flags[:2])}")
            if not failing_lines:
                for idx, scene in enumerate(package.get("scenes") or [], start=1):
                    if isinstance(scene, dict):
                        failing_lines.append(f"Line {idx}: \"{str(scene.get('text') or '').strip()}\"")

            feedback = (
                "Fix ONLY the flagged issues; preserve all passing lines and claim citations.\n"
                f"Reviewer reason: {str(qa.get('reason') or '').strip()}\n"
                f"Reviewer issues/grounding_note: {'; '.join(str(x) for x in issues[:8]) or '(none)'} / {str(qa.get('grounding_note') or '').strip() or '(none)'}\n"
                f"Exact failing lines/reasons:\n" + "\n".join(failing_lines[:8]) + "\n"
                f"Score {score}/100, grounding {grounding}/25, has_unsupported_number_or_fact={has_unsupported}.\n"
                f"Hard failures: {'; '.join(str(x) for x in hard[:10]) or '(none)'}\n"
                "Prior JSON:\n" + json.dumps(package, ensure_ascii=False)
            )[:12000]
            log.warning(
                "V2 QA blocked (%s/100, grounding %s/25, unsupported=%s) qa_repairs_used=%s/%s issues=%s grounding_note=%s",
                score, grounding, has_unsupported, qa_repairs_used, max_qa_repairs,
                truncate("; ".join(str(x) for x in issues) or "(none)", 500),
                truncate(str(qa.get('grounding_note') or '') or '(none)', 300),
            )
            if qa_repairs_used < max_qa_repairs:
                qa_repairs_used += 1
                continue

            # Use best valid attempt if it passes gate; otherwise fail with best score.
            if best_package is not None and best_qa is not None:
                bp_score = int(best_qa.get("score") or 0)
                bp_grounding = int(best_qa.get("grounding") or 0)
                bp_passed = _v2_qa_gate_passed(best_qa, best_package, fact_packet)
                if bp_passed:
                    package, qa = best_package, best_qa
                    log.warning("V2 using best valid attempt after repairs: %s/100 grounding %s/25", bp_score, bp_grounding)
                    break
                return self._skip_v2(
                    idea_id,
                    f"V2 QA blocked after 2 repairs: best {bp_score}/100, grounding {bp_grounding}/25",
                )
            return self._skip_v2(
                idea_id,
                f"V2 QA blocked after 2 repairs: {score}/100, grounding {grounding}/25",
            )

        assert package is not None and qa is not None
        script = str(package.get("script") or "").strip()
        scenes = list(package.get("scenes") or [])
        from llm import V2_HARD_WORD_MAX, V2_HARD_WORD_MIN
        if len(scenes) != 6 or not V2_HARD_WORD_MIN <= len(script.split()) <= V2_HARD_WORD_MAX:
            return self._skip_v2(idea_id, "V2 writer returned an invalid 6-scene package")

        cache_dir = workspace_cache(self.cfg, idea_id) if self.cfg.v2_stage_cache_enabled else None
        progress("voiceover", idea_id=idea_id)
        checkpoint("voiceover_start", idea_id=idea_id)
        voice_stats: dict[str, Any] = {}
        voice = synthesize_v2_voice(
            script, workdir / "voice.wav", self.cfg,
            cache_dir=cache_dir, stats=voice_stats,
        )
        words, alignment_mode = align_words_v2_detailed(
            Path(voice["path"]),
            script,
            config=self.cfg,
            boundaries=voice.get("boundaries") or [],
        )
        checkpoint("voiceover_done", idea_id=idea_id, words=len(words), alignment_mode=alignment_mode)
        checkpoint("voiceover", idea_id=idea_id, words=len(words), alignment_mode=alignment_mode)
        if not words:
            return self._skip_v2(idea_id, "V2 word alignment produced no captions")
        if alignment_mode in {"duration_proportional", "groq_span_proportional", "edge_span_proportional"}:
            qa = dict(qa)
            qa.setdefault("qa_warnings", [])
            qa["qa_warnings"] = list(qa.get("qa_warnings") or []) + [f"alignment_fallback:{alignment_mode}"]

        cues = [
            {"kind": str(scene.get("sfx_cue") or "clue")}
            for scene in scenes
            if isinstance(scene, dict)
        ]
        checkpoint("audio_mix_start", idea_id=idea_id)
        mixed_audio = build_audio_mix(
            Path(voice["path"]), words, cues, workdir / "audio", self.cfg
        )
        checkpoint("audio_mix_done", idea_id=idea_id)
        checkpoint("audio_mix", idea_id=idea_id)

        progress("rendering", idea_id=idea_id)
        story_kind = str(
            fact_packet.get("kind") or idea.get("kind") or "documented"
        )
        shots: list[dict[str, Any]] = []
        for index, scene in enumerate(scenes):
            if not isinstance(scene, dict):
                return self._skip_v2(idea_id, f"V2 scene {index + 1} is not an object")
            shot = dict(scene)
            shot.setdefault("kind", story_kind)
            shot.setdefault("topic", package.get("title") or idea.get("title"))
            shots.append(shot)
        try:
            remaining_neurons = daily_remaining_neurons(self.cfg)
            pending_shorts = max(
                1,
                int(self.db.daily_limit()) - int(self.db.count_drafts_today()),
            )
        except Exception:
            remaining_neurons, pending_shorts = None, 1
        profile_name = choose_visual_profile(remaining_neurons, pending_shorts, self.cfg)
        visual_stats: dict[str, Any] = {}
        images, visuals_summary = generate_scene_images(
            shots, workdir / "visuals", self.cfg,
            cache_dir=cache_dir, profile=profile_name, stats=visual_stats,
        )
        record_quota_ledger({
            "stage": "v2_quota_ledger",
            "idea_id": idea_id,
            "visual_profile": visual_stats.get("profile") or profile_name,
            "hero_size": visual_stats.get("hero_size"),
            "insert_size": visual_stats.get("insert_size"),
            "ref_max": visual_stats.get("ref_max"),
            "estimated_neurons": visual_stats.get("estimated_neurons", 0.0),
            "estimated_full_neurons": visual_stats.get("estimated_full_neurons", 0.0),
            "plate_cache_hits": visual_stats.get("plate_cache_hits", 0),
            "flux_requests": visual_stats.get("flux_requests", 0),
            "tts_requests": voice_stats.get("tts_requests", 1),
            "voice_cache_hit": voice_stats.get("cache_hit", False),
            "narration_segments": 1,
            "groq_headers": last_groq_headers(),
            "remaining_neurons_before": remaining_neurons,
            "pending_shorts": pending_shorts,
        }, self.cfg)
        if len(images) != 6:
            return self._skip_v2(
                idea_id, f"V2 visuals produced {len(images)}/6 required scene plates"
            )

        renderdir = workdir / "render"
        checkpoint("render_pipeline_start", idea_id=idea_id)
        reel = render_v2_video(
            shots,
            images,
            words,
            mixed_audio,
            workdir / "reel.mp4",
            config=self.cfg,
            workdir=renderdir,
            vo_path=workdir / "audio" / "vo.wav",
            hook_headline=str(package.get("hook_headline") or ""),
            number_overlay=str(package.get("number_math_overlay") or ""),
        )
        checkpoint("render_pipeline_done", idea_id=idea_id, duration=reel.get("duration"), size_bytes=reel.get("size"))

        progress("quality_check", idea_id=idea_id)
        quality = _v2_controller_quality(qa)
        verdict = self.controller.review(
            reel["path"],
            title=str(package.get("title") or idea.get("title")),
            script=script,
            words=words,
            caption_path=renderdir / "captions.ass",
            niche=niche,
            video_mode="cinematic_story",
            quality=quality,
        )
        settings = self.db.get_settings()
        metadata = _v2_metadata(
            idea, package, fact_packet, qa, voice, visuals_summary, reel,
            alignment_mode=alignment_mode,
            auto_publish_v2=settings.get("v2_auto_publish") is True,
        )
        metadata["controller_checks"] = verdict.get("checks") or {}
        metadata["spoken_script"] = script
        ready, ready_reason = v2_auto_publish_ready(metadata, idea, self.db, settings)
        metadata["review_required"] = not ready
        metadata["auto_publish"] = ready
        metadata["duration_verified"] = v2_duration_verified(metadata)

        progress("storing", idea_id=idea_id)
        checkpoint("upload_start", idea_id=idea_id, size_bytes=reel.get("size"))
        object_path = f"idea-{idea_id}/v2-{uuid.uuid4().hex}.mp4"
        video_url = self.db.upload_video(reel["path"], object_path)
        if not video_url:
            raise RuntimeError("V2 Supabase Storage upload returned no URL")
        checkpoint("upload_done", idea_id=idea_id)
        checkpoint("upload", idea_id=idea_id)

        self.cfg.output_dir.mkdir(parents=True, exist_ok=True)
        slug = _safe_slug(str(package.get("title") or idea.get("title")))
        suffix = "v2-rejected" if not verdict["passed"] else f"v2-{slug}"
        archive = self.cfg.output_dir / f"idea-{idea_id}-{suffix}.mp4"
        shutil.copy2(reel["path"], archive)

        draft_status = "review" if verdict["passed"] else "rejected"
        from youtube_metadata import build_youtube_metadata, public_hashtag_tokens
        clean = build_youtube_metadata({
            "title": package.get("title") or idea.get("title"),
            "description": package.get("description") or "",
            "tags": package.get("tags") or [],
            "metadata": {"fact_packet": fact_packet},
        }, idea=idea)
        draft = self.db.create_draft({
            "idea_id": idea_id,
            "title": clean["title"],
            "description": clean["description"],
            "tags": public_hashtag_tokens(clean["hashtags"]),
            "script": script,
            "video_url": video_url,
            "status": draft_status,
            "scheduled_for": None,
            "video_mode": "cinematic_story",
            "metadata": metadata,
        })
        if not draft or draft.get("id") is None:
            raise RuntimeError("V2 draft insert returned no row")
        self.controller.record(draft["id"], verdict, metadata=metadata)
        self.db.set_idea_status(idea_id, "completed")

        result = {
            **draft,
            "publish": {"published": False, "reason": ready_reason},
            "mp4_path": str(archive.resolve()),
            "qa_score": metadata["qa_score"],
            "qa_mode": metadata["qa_mode"],
            "writer_model": metadata["writer_model"],
            "reviewer_model": metadata["reviewer_model"],
            "tts_engine": metadata["tts_engine"],
            "image_engine": metadata["image_engine"],
            "clip_count": metadata["clip_count"],
            "duration": metadata["duration_seconds"],
            "file_size": metadata["file_size_bytes"],
            "source_urls": metadata["source_urls"],
            "fact_packet": metadata["fact_packet"],
            "spoken_script": script,
        }
        if verdict["passed"]:
            concept_hash = topic_hash(str(package.get("title") or idea["title"]), niche)
            self.brain.remember(
                niche,
                str(package.get("title") or idea["title"]),
                str(scenes[0].get("text") or "")[:160],
                source_type=idea.get("source_type") or "story_bank",
                performance_score=metadata["qa_score"],
                topic_hash_value=concept_hash,
            )
            self.brain.update_performance(concept_hash, metadata["qa_score"])
            if ready and draft_status == "review":
                try:
                    from uploader import publish_draft
                    publish_result = publish_draft(self.db, draft, allow_v2=True)
                    result["publish"] = publish_result
                    if publish_result.get("published"):
                        result["status"] = "posted"
                        result["youtube_video_id"] = publish_result["video_id"]
                        log.info(
                            "V2 draft %s auto-published · QA %s/100 · %s clips · %.1fs",
                            draft["id"], metadata["qa_score"], metadata["clip_count"],
                            metadata["duration_seconds"],
                        )
                    else:
                        log.warning(
                            "V2 draft %s held in review: %s",
                            draft["id"], publish_result.get("reason"),
                        )
                except Exception as exc:
                    result["publish"] = {"published": False, "reason": str(exc)}
                    log.warning("V2 draft %s auto-publish failed: %s", draft["id"], exc)
            else:
                log.info(
                    "V2 draft %s saved for visual review (%s) · QA %s/100 · %s clips · %.1fs",
                    draft["id"], ready_reason, metadata["qa_score"], metadata["clip_count"],
                    metadata["duration_seconds"],
                )
        else:
            log.warning(
                "V2 draft %s blocked by media QA · %s · %s",
                draft["id"], verdict["quality_score"], verdict["reason"],
            )
        return result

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
        meta = idea.get("metadata") or {}
        has_v2 = bool(meta.get("v2_pipeline") == "cinematic_story" or meta.get("fact_packet") or
                      "[[KLIPR_V2_METADATA:" in str(idea.get("transcript") or ""))
        if has_v2 and video_mode != "animated_2d":
            video_mode = "cinematic_story"
        context = self.brain.context_for(niche, title=idea["title"])
        if context.get("duplicate"):
            self.db.skip_idea(idea_id, "Duplicate topic")
            log.info("Idea %s duplicates a Brain memory — skipping", idea_id)
            return None

        # Pre-generation dedup: reject a normalized canonical_topic +
        # central_claim + payoff collision BEFORE any LLM/TTS/FLUX call.
        try:
            collision = self.db.is_posted_topic(idea, exclude_idea_id=idea_id)
            if isinstance(collision, dict) and collision:
                self.db.skip_idea(idea_id, "Duplicate posted story")
                log.info(
                    "Idea %s duplicates posted story %s — skipping before generation",
                    idea_id, collision.get("id") or collision.get("title"),
                )
                return None
        except Exception as exc:
            log.warning("Pre-generation dedup check failed for idea %s: %s", idea_id, exc)

        job_id = os.getenv("KLIPR_JOB_ID") or uuid.uuid4().hex
        if not self.db.claim_idea(idea_id, job_id):
            log.info("Idea already claimed or daily capacity exhausted")
            return None
        workdir = Path(tempfile.mkdtemp(prefix=f"idea-{idea_id}-", dir=self._ensure_temp()))
        animated = video_mode == "animated_2d"
        motion = video_mode == "motion_graphics"
        web_mode = animated or motion
        mode_label = (
            "2D animated" if animated
            else "motion graphics" if motion
            else "cinematic story V2" if video_mode == "cinematic_story"
            else "dark cinematic"
        )
        log.info(
            "Producing idea %s · %s · %.2fx · %s · %s",
            idea_id, niche, float(idea.get("velocity_multiplier") or 0),
            mode_label,
            truncate(idea["title"], 70),
        )

        try:
            if video_mode == "cinematic_story":
                # V2 is deliberately separate: no fallback scripts, no legacy QA
                # heuristic, no auto-publish. Only approved facts reach render.
                return self._run_v2(idea, idea_id, niche, context, workdir)

            progress("scripting", idea_id=idea_id)
            # 1 — 4-act story + scene tags (Brain-guided) -----------------------
            package = generate_package(
                idea, niche=niche, config=self.cfg, brain_context=context,
                video_mode=video_mode,
            )
            scenes: list[dict[str, Any]] = package["scenes"]
            if package.get("fallback"):
                return self._skip_v2(idea_id, "Fallback scripts cannot enter rendering")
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
                if quality.get("status") == "qa_pending":
                    return self._skip_v2(idea_id, "qa_pending: rendering blocked")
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
                    return self._skip_v2(idea_id, "Script QA failed after repair")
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

        except Exception as exc:
            reason = truncate(str(exc) or exc.__class__.__name__, 500)
            log.exception("Production failed for idea %s: %s", idea_id, reason)
            self.db.fail_idea(idea_id, reason, retryable=True)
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

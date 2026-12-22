"""Scout — a 24/7 multi-source trend spider, all $0 and key-free.

Sources:
  1. YouTube channel RSS + optional Data API refinement (outlier math).
  2. yt-dlp date-sorted keyword search per niche (fresh breakout pool), plus a
     dedicated Panchatantra / Akbar-Birbal / Mythology / AI-Tech feed set.
  3. YouTube trending feed (region-aware, yt-dlp).
  4. Google News RSS (`when:1d`) for breaking stories in tracked niches.
  5. Reddit hot Atom/RSS feeds for high-engagement story discussions.
  6. V2 evidence discovery (cloud/fast path): curated story-bank rotation,
     Live Hindustan RSS and Wikipedia On This Day — each with a fact packet.
     This path never uses YouTube search, Google News or Reddit discovery.

Genuine breakout velocity is ``views ÷ age_hours`` for each fresh upload,
divided by the niche baseline (median of the pool, floored at a sane static
baseline). Every candidate is hashed against the Central Brain, duplicates are
recorded but skipped, and each surviving idea is auto-assigned the studio mode
that fits it best (`cinematic_story`, `animated_2d`, `motion_graphics` or
`cinematic`). V2 candidates default to `cinematic_story`.

Run manually:  python scout.py --once [--niche "mythology"]
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import statistics
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from brain import Brain, topic_hash
from config import CFG, Config
from db import Database
from media import (
    fetch_channel_feed,
    fetch_google_news,
    fetch_reddit_hot,
    fetch_transcript,
    fetch_youtube_trending,
    fetch_ytdlp_info,
    fetch_youtube_metadata,
    looks_like_short,
    search_youtube,
)
from utils import clamp, setup_logging, truncate

log = logging.getLogger("klipr.scout")


class CloudFallback(Exception):
    """Stop the entire yt-dlp pass after its first bot challenge."""


def _slug(text: str, limit: int = 32) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (value or "general")[:limit]


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in values if value and value.strip()))


# Signals that a headline/thread can carry a 30-second Hindi story. English and
# Devanagari both count because the writer converts the source into Hindi.
STORY_SIGNALS = (
    "mystery", "mysterious", "unsolved", "unexplained", "paranormal", "haunted",
    "ghost", "disappeared", "vanished", "missing", "secret", "conspiracy",
    "strange", "creepy", "horror", "nightmare", "psychology", "experiment",
    "brain", "mind", "cult", "ritual", "curse", "sighting", "impossible",
    "warning", "last", "found", "body", "murder", "case", "police", "true story",
    "india", "viral", "रहस्य", "गायब", "अनसुलझा", "भूत", "श्राप", "रात", "डर",
    "सच", "खौफ", "जांच", "अजीब", "रिपोर्ट", "सबूत",
)
LISTICLE_HINTS = (
    "top 10", "top 5", "top 3", "reasons", "facts", "tips", "tutorial",
    "review", "recipe", "unboxing", "how to",
)

# media.py logs and swallows yt-dlp failures, including YouTube's bot check, so
# a scout pass must watch the media logger as well as catch raised exceptions.
# One detection is enough to stop every remaining yt-dlp call in that pass.
YOUTUBE_BOT_MARKERS = (
    "sign in to confirm you're not a bot",
    "sign in to confirm you are not a bot",
    "confirm you're not a robot",
    "unusual traffic",
    "captcha",
)
# media.py uses a 20s yt-dlp socket timeout; a fast cloud pass must not inherit
# it. One bounded search is enough for snippets, then News/Reddit carry on.
YOUTUBE_FAST_TIMEOUT_SECONDS = 2.0


def _is_bot_check(error: BaseException | str | None) -> bool:
    text = str(error or "").lower()
    return any(marker in text for marker in YOUTUBE_BOT_MARKERS)


class _ScoutPass:
    """Per-pass YouTube budget shared by every scout helper.

    ``snippet_only`` skips per-video enrichment, transcripts and trending.
    ``ytdlp_blocked`` additionally skips YouTube searches after a bot check,
    since another search from the same cloud IP would hit the same wall.
    """

    def __init__(self, config: Config) -> None:
        self.snippet_only = bool(getattr(config, "low_memory_mode", False))
        self.ytdlp_blocked = False

    def mark_bot_check(self, error: BaseException | str | None = None) -> None:
        first_detection = not self.ytdlp_blocked
        self.snippet_only = True
        self.ytdlp_blocked = True
        if first_detection:
            log.warning("YouTube bot check detected; using snippet-only scout for this pass")

    def observe(self, error: BaseException | str | None) -> None:
        if _is_bot_check(error):
            self.mark_bot_check(error)


class _BotCheckLogHandler(logging.Handler):
    """Observe media.py's swallowed yt-dlp errors without changing log output."""

    def __init__(self, state: _ScoutPass) -> None:
        super().__init__()
        self._state = state
        self._thread_id = threading.get_ident()

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self._thread_id:
            return
        self._state.observe(record.getMessage())


def _call_ytdlp(
    state: _ScoutPass | None,
    fn: Callable[..., Any],
    *args: Any,
    fallback: Any = None,
    timeout: float | None = None,
    **kwargs: Any,
) -> Any:
    """Run one yt-dlp helper, returning ``fallback`` once the pass is blocked.

    ``timeout`` is used only by the fast cloud path: the helper runs on a daemon
    thread so a stalled cloud-IP request cannot hold the scout past its budget.
    """
    empty = fallback() if callable(fallback) else fallback
    if state is not None and state.ytdlp_blocked:
        raise CloudFallback()

    name = getattr(fn, "__name__", "yt-dlp")

    def invoke() -> Any:
        try:
            value = fn(*args, **kwargs)
            if state and state.ytdlp_blocked:
                raise CloudFallback()
            return value
        except Exception as exc:
            if state is not None:
                state.observe(exc)
            if isinstance(exc, CloudFallback) or (state and state.ytdlp_blocked):
                raise CloudFallback() from exc
            log.warning("yt-dlp helper %s failed: %s", name, exc)
            return empty

    if timeout is None:
        return invoke()

    result: list[Any] = []

    def worker() -> None:
        result.append(invoke())

    thread = threading.Thread(target=worker, daemon=True, name=f"klipr-{name}")
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        log.warning("yt-dlp helper %s exceeded %.1fs; using fallback", name, timeout)
        return empty
    return result[0] if result else empty


def _snippet_engagement(title: str, description: str) -> float:
    """Bounded story-signal strength from a search snippet, not fake view data."""
    text = f"{title} {description}".lower()
    hits = sum(1 for signal in STORY_SIGNALS if signal in text)
    bonus = (0.5 if re.search(r"\d", title) else 0.0) + (0.5 if "?" in title else 0.0)
    return round(min(4.0, 1.5 + hits * 0.5 + bonus), 2)


def _candidate_entry(entry: dict[str, Any], *, snippet_only: bool, min_views: int) -> bool:
    """Snippet mode keeps story-like results that lack duration/view metadata."""
    title = str(entry.get("title") or "").strip()
    description = str(entry.get("description") or "")
    short = looks_like_short(title, description, int(entry.get("duration_seconds") or 0))
    if snippet_only:
        return bool(title) and (short or _snippet_engagement(title, description) >= 2.0)
    return short and int(entry.get("views") or 0) >= min_views


# Dedicated spider feeds. Each entry is ``(search query, niche label)`` and is
# searched on YouTube newest-first; the niche label also drives mode assignment.
SPIDER_FEEDS: tuple[tuple[str, str], ...] = (
    ("पंचतंत्र की कहानियाँ shorts", "panchatantra"),
    ("अकबर बीरबल shorts", "akbar birbal"),
    ("भारतीय मिथक shorts", "mythology"),
    ("AI news hindi shorts", "ai tech"),
)

# Legacy niche labels. Kept for reference; V2 auto-assignment now always uses
# cinematic_story, and callers can still pass an explicit payload video_mode.
_NICHE_MODE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "animated_2d",
        (
            "panchatantra", "akbar", "birbal", "tenali", "katha", "kahani",
            "mythology", "myth", "folk", "fairy", "ramayan", "mahabharat",
            "krishna", "moral story", "bedtime", "बाल कहानी", "पंचतंत्र",
            "अकबर", "बीरबल", "मिथक", "कहानी",
        ),
    ),
    (
        "motion_graphics",
        (
            "ai", "tech", "business", "startup", "productivity", "finance",
            "money", "marketing", "tools", "apps", "software", "science",
            "psychology facts", "explainer", "टेक", "बिजनेस", "तथ्य",
        ),
    ),
    (
        "cinematic",
        (
            "mystery", "unsolved", "unexplained", "horror", "ghost", "haunted",
            "true crime", "conspiracy", "paranormal", "creepy", "dark history",
            "रहस्य", "भूत", "डरावनी", "अनसुलझा",
        ),
    ),
)


def assign_video_mode(title: str, source_type: str, niche: str = "") -> str:
    """Pick the studio mode that fits a candidate best.

    V2 discovery sources (story bank, Live Hindustan, Wikipedia) and every
    storytelling/news/mystery/science/history candidate use `cinematic_story`.
    News candidates are never auto-assigned `motion_graphics`. Callers that
    need a different format can still pass an explicit ``video_mode`` in the
    payload; ``niche`` is accepted for compatibility.
    """
    del title, source_type, niche
    return "cinematic_story"


def _median(values: list[float]) -> float:
    """Lower median of the positive values.

    The spider pool is right-skewed (one viral hit plus many quiet uploads), so
    a lower median is the honest "typical upload" baseline; a plain median with
    only a handful of enriched rows can be dragged up by the hit itself and hide
    every other breakout.
    """
    clean = [float(value) for value in values if value > 0]
    if not clean:
        return 0.0
    return float(statistics.median_low(clean))


def _age_hours(published_ts: int, now: float | None = None) -> float:
    """Age of an upload in hours (0 when the timestamp is unknown)."""
    if not published_ts or published_ts <= 0:
        return 0.0
    now = now if now is not None else time.time()
    return max(0.0, (now - float(published_ts)) / 3600.0)


def _views_per_hour(views: int, age_hours: float) -> float:
    """Fresh views/hour. Very new uploads get a 2-hour floor to stop noise."""
    if views <= 0 or age_hours <= 0:
        return 0.0
    return float(views) / max(2.0, age_hours)


def story_score(
    title: str,
    transcript: str | None,
    velocity: float,
    source_type: str,
) -> int:
    """Score a candidate 0–100 for viral Hindi story potential.

    The score is deliberately explainable: story signals in the title/excerpt,
    hook shape (numbers, questions), source freshness, velocity and transcript
    richness. It drives both the discovery floor and the Top-N daily curation.
    """
    title_text = title or ""
    text = f"{title_text} {transcript or ''}".lower()
    score = 42

    hits = sum(1 for signal in STORY_SIGNALS if signal in text)
    score += min(24, hits * 3)

    length = len(title_text)
    if 15 <= length <= 120:
        score += 6
    elif length > 160:
        score -= 6

    if re.search(r"\d", title_text):
        score += 4
    if "?" in title_text:
        score += 4

    score += {"reddit": 8, "news": 6, "youtube": 4}.get(source_type, 2)
    try:
        score += int(min(16.0, max(0.0, float(velocity or 0)) * 2.5))
    except (TypeError, ValueError):
        pass

    words = len((transcript or "").split())
    score += min(8, words // 90)

    if any(hint in title_text.lower() for hint in LISTICLE_HINTS):
        score -= 22
    if len(re.findall(r"[\u0900-\u097F]", text)) > 20:
        score += 4

    return int(clamp(score, 0, 100))


def _curated_bank_idea(row: dict[str, Any]) -> bool:
    """True only for verified story_bank.json entries with an approved fact packet.

    Curated stories are pre-vetted and carry three sourced facts; their compositional
    score (e.g. 69/100) must never cause them to be discarded as generic low-quality
    news/Wikipedia snippets.
    """
    if str(row.get("source_type") or "").strip().lower() != "story_bank":
        return False
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    packet = metadata.get("fact_packet") if isinstance(metadata.get("fact_packet"), dict) else {}
    facts = [
        fact for fact in (packet.get("facts") or [])
        if isinstance(fact, dict) and str(fact.get("statement") or "").strip()
    ]
    if len(facts) < 3 or not str(packet.get("source_url") or metadata.get("source_url") or "").strip():
        return False
    from cloud_scout import load_story_bank

    source_id = str(row.get("source_video_id") or "").strip().lower()
    source_id = re.sub(r"_(?:fresh|new|v2)_\d+$", "", source_id)
    source_id = re.sub(r"[^a-z0-9]+", "-", source_id).strip("-")
    bank_ids = {
        re.sub(r"[^a-z0-9]+", "-", str(entry.get("id") or "").strip().lower()).strip("-")
        for entry in load_story_bank()
    }
    return bool(source_id and source_id in bank_ids)


def _record(
    db: Database,
    brain: Brain,
    seen_hashes: set[str],
    payload: dict[str, Any],
    niche: str,
    dry_run: bool,
    config: Config = CFG,
) -> dict[str, Any] | None:
    """Score a candidate, then insert it as queued or skipped with a reason.

    The V2 denylist is enforced here as a backstop for every scout path, and
    any ``metadata`` (including the fact packet) is passed through untouched to
    ``db.insert_idea``.
    """
    from cloud_scout import is_denied_topic

    hash_value = topic_hash(payload["title"], niche)
    duplicate = hash_value in seen_hashes or brain.find_duplicate(payload["title"], niche)
    posted_collision = None
    try:
        candidate = {
            "title": payload.get("title"),
            "source_video_id": payload.get("source_video_id"),
            "transcript": payload.get("transcript") or payload.get("summary"),
            "metadata": payload.get("metadata") or {},
        }
        posted_collision = db.is_posted_topic(candidate)
    except Exception as exc:
        log.warning("Posted-topic dedup unavailable, failing closed: %s", exc)
        posted_collision = {"title": "dedup_unavailable"}
    denied = is_denied_topic(
        str(payload.get("title") or ""),
        str(payload.get("summary") or payload.get("transcript") or ""),
    )
    if denied:
        return None
    score = payload.get("story_score") if "story_score" in payload else story_score(
        str(payload.get("title") or ""),
        payload.get("transcript"),
        float(payload.get("velocity_multiplier") or 0),
        str(payload.get("source_type") or "youtube"),
    )
    payload = {**payload, "story_score": score}
    try:
        default_mode = db.get_settings().get("video_mode")
    except Exception:
        default_mode = None
    auto_mode = (
        assign_video_mode(
            str(payload.get("title") or ""),
            str(payload.get("source_type") or "youtube"),
            niche,
        )
        if getattr(config, "scout_auto_mode", True)
        else None
    )
    raw_mode = str(payload.get("video_mode") or auto_mode or default_mode or "")
    resolved_mode = config.resolve_video_mode(raw_mode)
    # Keep cinematic_story explicit so V2 fact-packet rows stay recognizable;
    # other explicit payload modes continue to be validated as before.
    payload["video_mode"] = (
        "cinematic_story" if raw_mode.strip().lower() == "cinematic_story" else resolved_mode
    )
    if denied:
        payload = {
            **payload,
            "status": "skipped",
            "skip_reason": "Blocked by V2 denylist",
        }
    elif posted_collision:
        title_low = str(payload.get("title") or "").lower()
        apple_hit = any(key in title_low for key in ("apple", "bullock", "isro"))
        payload = {
            **payload,
            "status": "skipped",
            "skip_reason": "duplicate_topic_apple_already_posted" if apple_hit
            else "duplicate_topic_already_posted",
        }
    elif duplicate:
        payload = {
            **payload,
            "status": "skipped",
            "skip_reason": "Duplicate topic",
        }
    elif score < config.min_story_score and not _curated_bank_idea(payload):
        payload = {
            **payload,
            "status": "skipped",
            "skip_reason": f"Low story score ({score}/100)",
        }
    else:
        seen_hashes.add(hash_value)
        payload = {**payload, "status": "queued", "skip_reason": None}

    log.info(
        "%s %-6s · %2s/100 · %.1fx · %s",
        "SKIP" if payload["status"] == "skipped" else "PICK",
        payload.get("source_type", "?"),
        score,
        float(payload.get("velocity_multiplier") or 0),
        truncate(payload["title"], 78),
    )
    if dry_run:
        return payload
    return db.insert_idea(payload)


# ---------------------------------------------------------------------------
# YouTube RSS / Data API outliers
# ---------------------------------------------------------------------------
def scout_channel(
    db: Database,
    channel: dict[str, Any],
    brain: Brain,
    seen_hashes: set[str],
    config: Config = CFG,
    dry_run: bool = False,
    state: _ScoutPass | None = None,
) -> list[dict[str, Any]]:
    channel_id = channel["channel_id"]
    avg_views = max(1, int(channel.get("avg_views") or config.fallback_avg_views))
    niche = str(channel.get("niche") or "general")

    try:
        feed = fetch_channel_feed(channel_id)
    except Exception as exc:
        log.warning("RSS failed for %s: %s", channel_id, exc)
        return []

    if not feed:
        log.info("%s returned no uploads", channel.get("channel_name") or channel_id)
        return []

    video_ids = [entry["video_id"] for entry in feed]
    metadata = fetch_youtube_metadata(video_ids, config)
    existing = db.existing_source_ids(video_ids)
    inserted: list[dict[str, Any]] = []

    for entry in feed[: max(1, config.scout_youtube_limit)]:
        video_id = entry["video_id"]
        if video_id in existing:
            continue

        info = metadata.get(video_id, {})
        views = int(info.get("views") or entry.get("views") or 0)
        title = info.get("title") or entry.get("title") or "Untitled"
        description = info.get("description") or ""
        duration = int(info.get("duration_seconds") or 0)

        needs_enrichment = (not metadata) or duration <= 0 or views <= 0
        if needs_enrichment and not (state and state.snippet_only):
            ytdlp = _call_ytdlp(state, fetch_ytdlp_info, video_id, fallback=dict)
            if ytdlp:
                views = views or int(ytdlp.get("views") or 0)
                title = title if title != "Untitled" else ytdlp.get("title", title)
                description = description or ytdlp.get("description", "")
                duration = duration or int(ytdlp.get("duration_seconds") or 0)

        velocity = round(views / avg_views, 2) if views else 0.0
        if velocity < config.velocity_threshold:
            continue
        if not looks_like_short(title, description, duration):
            continue

        transcript = ""
        if not dry_run and not (state and state.snippet_only):
            transcript = _call_ytdlp(
                state,
                fetch_transcript,
                video_id,
                config.temp_dir / "transcripts",
                config,
                fallback=str,
            )

        created = _record(
            db,
            brain,
            seen_hashes,
            {
                "source_video_id": video_id,
                "title": truncate(title, 240),
                "transcript": transcript or None,
                "views": views,
                "velocity_multiplier": velocity,
                "source_type": "youtube",
            },
            niche,
            dry_run,
            config,
        )
        if created:
            inserted.append(created)
        time.sleep(0.2)

    return inserted


# ---------------------------------------------------------------------------
# YouTube yt-dlp search / trending spider
# ---------------------------------------------------------------------------
def _scout_ytdlp_entries(
    db: Database,
    brain: Brain,
    seen_hashes: set[str],
    entries: list[dict[str, Any]],
    niche: str,
    config: Config = CFG,
    dry_run: bool = False,
    state: _ScoutPass | None = None,
) -> list[dict[str, Any]]:
    """Queue fresh YouTube results using either real velocity or snippets.

    Normal passes enrich the most viewed entries with a metadata lookup and
    require upload age before claiming a breakout. Low-memory or bot-blocked
    passes skip every per-video yt-dlp call and score the search snippet itself;
    the bounded snippet engagement is an explicit proxy, not invented views.
    """
    if not entries:
        return []

    snippet_only = bool(state and state.snippet_only)
    existing = db.existing_source_ids([entry["video_id"] for entry in entries])
    min_views = max(1, int(getattr(config, "scout_min_views", 50)))
    pool = [
        entry
        for entry in entries
        if entry["video_id"] not in existing
        and _candidate_entry(entry, snippet_only=snippet_only, min_views=min_views)
    ]
    if not pool:
        return []

    pool.sort(key=lambda entry: int(entry.get("views") or 0), reverse=True)
    inserted: list[dict[str, Any]] = []

    if snippet_only:
        log.info("Snippet-only YouTube pass · scoring %s result(s) without yt-dlp", len(pool))
        for entry in pool[: max(1, min(len(pool), 12))]:
            title = str(entry.get("title") or "").strip() or "Untitled"
            description = str(entry.get("description") or "")
            created = _record(
                db,
                brain,
                seen_hashes,
                {
                    "source_video_id": entry["video_id"],
                    "title": truncate(title, 240),
                    "transcript": truncate(description, 3000) or None,
                    "views": int(entry.get("views") or 0),
                    "velocity_multiplier": _snippet_engagement(title, description),
                    "source_type": "youtube",
                },
                niche,
                dry_run,
                config,
            )
            if created:
                inserted.append(created)
            time.sleep(0.05)
        return inserted

    enrich_limit = max(1, int(getattr(config, "scout_enrich_limit", 5)))
    enriched: list[dict[str, Any]] = []
    for entry in pool[:enrich_limit]:
        info = _call_ytdlp(state, fetch_ytdlp_info, entry["video_id"], fallback=dict)
        merged = {**entry}
        for key, value in info.items():
            if value:
                merged[key] = value
        enriched.append(merged)

    now = time.time()
    max_age_hours = float(getattr(config, "scout_max_age_hours", 168) or 168)
    # Age is required: only fresh uploads have meaningful views/hour, and an
    # old evergreen hit must never be mistaken for a breakout.
    fresh = [
        entry
        for entry in enriched
        if 0 < _age_hours(int(entry.get("published_ts") or 0), now) <= max_age_hours
    ]
    if not fresh:
        return []
    vphs = [
        _views_per_hour(
            int(entry.get("views") or 0),
            _age_hours(int(entry.get("published_ts") or 0), now),
        )
        for entry in fresh
    ]
    baseline = max(
        float(getattr(config, "scout_velocity_baseline", 2.0) or 2.0),
        _median(vphs),
    )
    threshold = float(getattr(config, "scout_velocity_threshold", 2.0) or 2.0)

    for entry in fresh:
        views = int(entry.get("views") or 0)
        age_hours = _age_hours(int(entry.get("published_ts") or 0), now)
        vph = _views_per_hour(views, age_hours)
        velocity = round(min(50.0, vph / baseline), 2) if baseline > 0 else 0.0
        if velocity < threshold:
            continue

        video_id = entry["video_id"]
        title = str(entry.get("title") or "Untitled")
        transcript = ""
        if not dry_run and not (state and state.snippet_only):
            transcript = _call_ytdlp(
                state,
                fetch_transcript,
                video_id,
                config.temp_dir / "transcripts",
                config,
                fallback=str,
            )

        log.info(
            "BREAKOUT %s · %.0f views · %.1fh old · %.0f/h (%.1fx) · %s",
            niche, views, age_hours, vph, velocity, truncate(title, 64),
        )
        created = _record(
            db,
            brain,
            seen_hashes,
            {
                "source_video_id": video_id,
                "title": truncate(title, 240),
                "transcript": transcript or str(entry.get("description") or "") or None,
                "views": views,
                "velocity_multiplier": velocity,
                "source_type": "youtube",
            },
            niche,
            dry_run,
            config,
        )
        if created:
            inserted.append(created)
        time.sleep(0.15)
    return inserted


def scout_youtube_search(
    db: Database,
    brain: Brain,
    seen_hashes: set[str],
    niche: str,
    query: str,
    config: Config = CFG,
    dry_run: bool = False,
    state: _ScoutPass | None = None,
) -> list[dict[str, Any]]:
    """Newest-first keyword search, used for each niche and the story feeds."""
    if state and state.ytdlp_blocked:
        return []
    limit = max(2, int(getattr(config, "scout_search_limit", 8)))
    if state and state.snippet_only:
        # One short search is enough for snippets; more calls are pure bot risk.
        limit = min(limit, 5)
    entries = _call_ytdlp(
        state,
        search_youtube,
        query,
        limit=limit,
        sort="date",
        fallback=list,
        timeout=YOUTUBE_FAST_TIMEOUT_SECONDS if state and state.snippet_only else None,
    )
    if not entries:
        return []
    log.info("Search %-18s %s fresh result(s) · %s", niche, len(entries), truncate(query, 48))
    return _scout_ytdlp_entries(
        db, brain, seen_hashes, entries, niche, config, dry_run, state
    )


def scout_trending(
    db: Database,
    brain: Brain,
    seen_hashes: set[str],
    config: Config = CFG,
    dry_run: bool = False,
    state: _ScoutPass | None = None,
) -> list[dict[str, Any]]:
    """Region-aware YouTube trending pool, filtered through breakout math."""
    if state and state.snippet_only:
        return []
    region = str(getattr(config, "scout_trending_region", "IN") or "IN")
    entries = _call_ytdlp(
        state, fetch_youtube_trending, region, limit=25, fallback=list
    )
    if not entries:
        return []
    log.info("Trending %s · %s result(s)", region, len(entries))
    return _scout_ytdlp_entries(
        db, brain, seen_hashes, entries, "trending", config, dry_run, state
    )


# ---------------------------------------------------------------------------
# Google News
# ---------------------------------------------------------------------------
def scout_news(
    db: Database,
    brain: Brain,
    seen_hashes: set[str],
    channels: list[dict[str, Any]],
    config: Config = CFG,
    dry_run: bool = False,
    niche_filter: str | None = None,
) -> list[dict[str, Any]]:
    niches = _unique(
        [str(channel.get("niche") or "") for channel in channels]
        + [str(niche) for niche in config.news_niches]
    )
    if niche_filter:
        needle = niche_filter.strip().lower()
        matches = [niche for niche in niches if needle in niche.lower()]
        niches = matches or [niche_filter.strip()]
    # Keep scans bounded and polite while still covering 50–100+ candidates.
    niches = niches[:8]
    if not niches:
        return []

    inserted: list[dict[str, Any]] = []
    for niche in niches:
        for story in fetch_google_news(niche, limit=config.scout_news_limit):
            title = story["title"]
            source = story.get("source") or ""
            if source and title.endswith(f" - {source}"):
                title = title[: -(len(source) + 3)].strip()
            summary = story.get("summary") or title
            source_id = f"news:{_slug(niche)}:{topic_hash(title, niche)[:18]}"
            created = _record(
                db,
                brain,
                seen_hashes,
                {
                    "source_video_id": source_id,
                    "title": truncate(title, 240),
                    "transcript": truncate(
                        f"{summary}\n\nSource: {source or 'Google News'}\n{story.get('url') or ''}",
                        3000,
                    ),
                    "views": 0,
                    "velocity_multiplier": 3.0,
                    "source_type": "news",
                },
                niche,
                dry_run,
                config,
            )
            if created:
                inserted.append(created)
        time.sleep(0.2)
    return inserted


# ---------------------------------------------------------------------------
# Reddit hot
# ---------------------------------------------------------------------------
def scout_reddit(
    db: Database,
    brain: Brain,
    seen_hashes: set[str],
    config: Config = CFG,
    dry_run: bool = False,
    niche_filter: str | None = None,
) -> list[dict[str, Any]]:
    inserted: list[dict[str, Any]] = []
    subreddits = list(config.reddit_subreddits)[:8]
    if niche_filter:
        needle = niche_filter.strip().lower()
        matches = [
            subreddit
            for subreddit in subreddits
            if needle in subreddit.replace("-", " ").lower()
        ]
        # A custom niche filter has no matching subreddit feed; skip Reddit
        # rather than filing unrelated threads under it.
        subreddits = matches
    for subreddit in subreddits:
        # Reddit caps the public feed; keep the request bounded.
        for post in fetch_reddit_hot(subreddit, limit=config.scout_reddit_limit):
            score = int(post.get("score") or 0)
            comments = int(post.get("comments") or 0)
            is_rss = bool(post.get("rss"))
            if not is_rss and score < 50 and comments < 10:
                continue
            niche = subreddit.replace("-", " ")
            source_id = f"reddit:{_slug(niche)}:{post['id']}"
            if is_rss:
                # RSS has no vote counts: use hot-list position as engagement.
                rank = int(post.get("hot_rank") or 0)
                engagement = round(max(2.0, 7.5 - rank * 0.4), 2)
                metrics = f"Reddit r/{subreddit} hot thread (#{rank + 1})"
            else:
                engagement = round(max(1.0, min(8.0, (score / 500) + (comments / 200))), 2)
                metrics = f"Reddit r/{subreddit}: {score} upvotes, {comments} comments"
            created = _record(
                db,
                brain,
                seen_hashes,
                {
                    "source_video_id": source_id,
                    "title": truncate(post["title"], 240),
                    "transcript": truncate(
                        f"{post.get('summary') or post['title']}\n\n"
                        f"{metrics}\n"
                        f"{post.get('url') or ''}",
                        3000,
                    ),
                    "views": score,
                    "velocity_multiplier": engagement,
                    "source_type": "reddit",
                },
                niche,
                dry_run,
                config,
            )
            if created:
                inserted.append(created)
        time.sleep(0.3)
    return inserted


def curate_daily_top(
    db: Database,
    config: Config = CFG,
    dry_run: bool = False,
    top_n: int | None = None,
) -> list[dict[str, Any]]:
    """Stage 2 of the funnel: keep only the best 4–5 queued stories of the day.

    Everything below the cut is marked `skipped` with an explicit score reason so
    the dashboard shows exactly why a candidate did not become a video.
    """
    limit = max(1, min(config.max_daily_limit, int(top_n or config.daily_top_n)))
    queued = db.get_queued_ideas(limit=400)
    queued.sort(
        key=lambda row: (
            int(row.get("story_score") or 0),
            float(row.get("velocity_multiplier") or 0),
        ),
        reverse=True,
    )
    if len(queued) <= limit:
        return queued

    # Verified curated bank stories stay queued even when they rank below the
    # daily shortlist; low-score filtering still applies to generic candidates.
    kept = queued[:limit] + [idea for idea in queued[limit:] if _curated_bank_idea(idea)]
    kept_ids = {idea["id"] for idea in kept}
    dropped = [idea for idea in queued if idea["id"] not in kept_ids]
    for idea in dropped:
        score = int(idea.get("story_score") or 0)
        reason = f"Low story score ({score}/100)"
        log.info("CURATE skip · %s · %s", reason, truncate(str(idea.get("title") or ""), 70))
        if not dry_run:
            db.skip_idea(int(idea["id"]), reason)
    log.info(
        "Top-%s curation kept %s story(ies), skipped %s lower-scoring candidate(s)",
        limit, len(kept), len(dropped),
    )
    return kept


def _spider_queries(
    channels: list[dict[str, Any]],
    config: Config,
    niche_filter: str | None = None,
) -> list[tuple[str, str]]:
    """Return ``(niche, query)`` pairs for the yt-dlp spider.

    The feed set covers Panchatantra, Akbar-Birbal, Mythology and AI-Tech, and
    every tracked/news niche gets one newest-first Shorts search. A dashboard
    niche filter narrows everything to the matching feeds.
    """
    feeds: list[tuple[str, str]] = list(SPIDER_FEEDS)
    niches = _unique(
        [str(channel.get("niche") or "") for channel in channels]
        + [str(niche) for niche in config.news_niches]
    )

    if niche_filter:
        needle = niche_filter.strip().lower()
        matched_feeds = [
            (query, label)
            for query, label in feeds
            if needle in label.lower()
            or label.lower() in needle
            or needle in query.lower()
        ]
        feeds = matched_feeds or [(niche_filter.strip(), niche_filter.strip())]
        matched_niches = [niche for niche in niches if needle in niche.lower()]
        niches = matched_niches or (
            [] if matched_feeds else [niche_filter.strip()]
        )

    queries = [(niche, f"{niche} shorts") for niche in niches[:8]]
    queries.extend((label, query) for query, label in feeds)

    deduped: list[tuple[str, str]] = []
    seen_queries: set[str] = set()
    for niche, query in queries:
        key = query.strip().lower()
        if key and key not in seen_queries:
            seen_queries.add(key)
            deduped.append((niche, query))
    return deduped[:12]


def _scout_full(
    db: Database | None = None,
    config: Config = CFG,
    dry_run: bool = False,
    niche: str | None = None,
) -> list[dict[str, Any]]:
    state = _ScoutPass(config)
    # media.py logs and swallows yt-dlp errors, so watch its logger for the
    # cloud-IP bot check even when every helper returns an empty result.
    media_log = logging.getLogger("klipr.media")
    bot_handler = _BotCheckLogHandler(state)
    media_log.addHandler(bot_handler)
    try:
        db = db or Database(config)
        channels = db.get_active_channels()
        brain = Brain(db)
        seen_hashes: set[str] = set()

        if niche:
            needle = niche.strip().lower()
            channels = [
                channel
                for channel in channels
                if needle in str(channel.get("niche") or "").lower()
            ]
            log.info("Scout Now · niche filter: %s", niche)

        if state.snippet_only:
            log.info("Fast cloud scout: search snippets + News + Reddit only")
        if channels:
            log.info(
                "Scanning %s YouTube channel(s) · threshold %.1fx",
                len(channels),
                config.velocity_threshold,
            )
        else:
            log.warning(
                "No active YouTube channels for this pass — running spider + News + Reddit."
            )

        all_new: list[dict[str, Any]] = []
        if state.snippet_only:
            log.info("Fast cloud scout: skipping channel enrichment")
        else:
            for channel in channels:
                all_new.extend(
                    scout_channel(db, channel, brain, seen_hashes, config, dry_run, state)
                )
                if state.ytdlp_blocked:
                    break

        # yt-dlp newest-first search per niche + the dedicated story feeds.
        queries = _spider_queries(channels, config, niche)
        if state.snippet_only:
            queries = queries[:1]
        for search_niche, query in queries:
            if state.ytdlp_blocked:
                log.info("Skipping remaining YouTube searches after bot check")
                break
            all_new.extend(
                scout_youtube_search(
                    db, brain, seen_hashes, search_niche, query, config, dry_run, state
                )
            )

        # Trending is global and yt-dlp-backed; skip on filtered/fast passes.
        if not niche and not state.snippet_only:
            all_new.extend(scout_trending(db, brain, seen_hashes, config, dry_run, state))

        all_new.extend(
            scout_news(
                db, brain, seen_hashes, channels, config, dry_run, niche_filter=niche
            )
        )
        all_new.extend(
            scout_reddit(
                db, brain, seen_hashes, config, dry_run, niche_filter=niche
            )
        )

        picked = sum(1 for idea in all_new if idea.get("status") == "queued")
        duplicates = sum(
            1 for idea in all_new if idea.get("skip_reason") == "Duplicate topic"
        )
        low_score = sum(
            1
            for idea in all_new
            if str(idea.get("skip_reason") or "").startswith("Low story score")
        )

        # Stage 2 — deep discovery is wide, but only the top 4–5 stories survive.
        top = curate_daily_top(db, config, dry_run=dry_run)
        log.info(
            "Scout funnel: %s scanned → %s queued → top %s shortlisted "
            "(duplicates %s, low score %s)",
            len(all_new), picked, len(top), duplicates, low_score,
        )
        return all_new
    finally:
        media_log.removeHandler(bot_handler)
        bot_handler.close()


_CLOUD_SOURCE_BONUS = {
    "news": 3,
    "story_bank": 4,
    "hindustan": 3,
    "wikipedia": 4,
    "reddit": 2,
    "youtube": 2,
}


def cloud_story_score(title: str, summary: str, source: str) -> int:
    """Calibrate V2 snippets without inventing view counts or velocity.

    Denied topics and generic Top-N/listicle snippets stay under the publishing
    floor (<60). Curated story-bank, Hindustan and Wikipedia stories start at
    65 and rise with independent signals and Hindi specificity.
    """
    from cloud_scout import is_denied_topic

    title_text = str(title or "")
    summary_text = str(summary or "")
    if is_denied_topic(title_text, summary_text):
        return 40
    text = f"{title_text} {summary_text}".lower()
    hits = sum(signal in text for signal in STORY_SIGNALS)
    if len(title_text.strip()) < 16 or any(h in title_text.lower() for h in LISTICLE_HINTS):
        return 40
    if not hits and len(summary_text.split()) < 12:
        return 52
    return min(95, 65 + min(18, hits * 3)
               + (6 if re.search(r"[\u0900-\u097f]", text) else 0)
               + (3 if "?" in title_text or re.search(r"\d", title_text) else 0)
               + _CLOUD_SOURCE_BONUS.get(str(source or "").strip().lower(), 2))


def _cloud_pass(db: Database, config: Config, dry_run: bool, niche: str | None) -> list[dict[str, Any]]:
    """Evidence-backed V2 pass: bank rotation + Hindustan + Wikipedia only."""
    from cloud_scout import discover, is_denied_topic, load_story_bank

    query = niche or (
        config.news_niches[int(time.time() // 3600) % max(1, len(config.news_niches))]
        if config.news_niches else (niche or "भारत रहस्य")
    )
    subreddit = (config.reddit_subreddits or ("Damnthatsinteresting",))[0]
    bank_ids = [str(entry.get("id")) for entry in load_story_bank() if entry.get("id")]
    existing_ids = set(db.existing_source_ids(bank_ids) or ())
    candidates = discover(query, subreddit, existing_ids=existing_ids)
    brain, seen = Brain(db), set()
    rows = []
    ranked = sorted(
        candidates,
        key=lambda entry: cloud_story_score(
            str(entry.get("title") or ""),
            str(entry.get("summary") or ""),
            str(entry.get("source_type") or ""),
        ),
        reverse=True,
    )
    for entry in ranked[:16]:
        title = str(entry.get("title") or "").strip()
        summary = str(entry.get("summary") or "")
        if not title or is_denied_topic(title, summary):
            continue
        source = str(entry.get("source_type") or "story_bank")
        identifier = str(entry.get("id") or "")
        source_id = (
            identifier if source in {"story_bank", "youtube"}
            else f"{source}:{identifier or topic_hash(title, query)[:24]}"
        )
        if not source_id or source_id in set(db.existing_source_ids([source_id]) or ()):
            continue
        metadata = {
            "fact_packet": entry.get("fact_packet"),
            "facts": entry.get("facts") or [],
            "kind": entry.get("kind") or "documented",
            "source_url": entry.get("source_url") or "",
            "topic": title,
        }
        row = _record(db, brain, seen, {
            "source_video_id": source_id,
            "title": truncate(title, 240),
            "transcript": truncate(summary, 3000) or None,
            "source_type": source,
            "views": 0,
            "velocity_multiplier": 0,
            "story_score": cloud_story_score(title, summary, source),
            "metadata": metadata,
        }, query, dry_run, config)
        if row:
            rows.append(row)
    curate_daily_top(db, config, dry_run)
    return rows


def scout_once(db: Database | None = None, config: Config = CFG, dry_run: bool = False,
               niche: str | None = None) -> list[dict[str, Any]]:
    db = db or Database(config)
    if config.low_memory_mode or os.getenv("RENDER"):
        return _cloud_pass(db, config, dry_run, niche)
    try:
        return _scout_full(db, config, dry_run, niche)
    except CloudFallback:
        log.info("Bot challenge: switching to HTTP snippets for this pass")
        return _cloud_pass(db, config, dry_run, niche)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Spider YouTube, News and Reddit for viral Hindi story ideas."
    )
    parser.add_argument("--once", action="store_true", help="single pass (default)")
    parser.add_argument("--dry-run", action="store_true", help="log only, do not write to Supabase")
    parser.add_argument("--niche", default=None, help="only scan feeds matching this niche")
    args = parser.parse_args()

    config = CFG
    setup_logging(config.log_level)
    lock_path = os.environ.get("KLIPR_SCOUT_LOCK")
    try:
        scout_once(config=config, dry_run=args.dry_run, niche=args.niche)
    except Exception:
        log.exception("Scout crashed")
        return 1
    finally:
        if lock_path:
            try:
                Path(lock_path).unlink(missing_ok=True)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

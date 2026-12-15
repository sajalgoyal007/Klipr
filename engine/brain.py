"""Central Brain — long-term topic memory and niche hook intelligence.

The Brain is deliberately small and dependency-free:
  • hashes normalized topics so the multi-source scout can reject duplicates;
  • remembers every produced concept and its winning hook;
  • surfaces top-performing hooks + recently covered angles for the LLM writer.

If the v2 migration has not been applied yet, every method degrades gracefully
(logs once) so the rest of the pipeline keeps running.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Iterable

from db import Database

log = logging.getLogger("klipr.brain")

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can", "could",
    "did", "do", "does", "for", "from", "had", "has", "have", "he", "her", "his",
    "how", "i", "if", "in", "into", "is", "it", "its", "just", "me", "more", "my",
    "no", "not", "of", "on", "or", "our", "out", "she", "so", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "to", "up", "was", "we", "were",
    "what", "when", "where", "which", "who", "why", "will", "with", "you", "your",
}

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9'’%-]*")


def normalize_topic(text: str) -> str:
    """Normalize a title/topic into stable, order-insensitive tokens."""
    clean = re.sub(r"https?://\S+", " ", (text or "").lower())
    clean = re.sub(r"#\w+", " ", clean)
    tokens = [
        token.strip("'’-")
        for token in _WORD_RE.findall(clean)
        if token not in STOPWORDS and len(token) > 1
    ]
    # Order-insensitive hashing catches "AI edits video" vs "video edits by AI".
    return " ".join(sorted(dict.fromkeys(tokens))[:16])


def topic_hash(title: str, niche: str | None = None) -> str:
    """Stable SHA-256 hash used as the Central Brain dedupe key."""
    payload = f"{normalize_topic(niche or 'general')}|{normalize_topic(title)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _idea_text(idea: dict[str, Any]) -> str:
    return f"{idea.get('title') or ''}\n{idea.get('transcript') or ''}"


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in _WORD_RE.findall((text or "").lower())
        if token not in STOPWORDS and len(token) > 2
    }


def infer_niche(idea: dict[str, Any], channels: Iterable[dict[str, Any]] = ()) -> str:
    """Best-effort niche for a source idea without adding a new DB column.

    News/Reddit source ids carry their query niche (e.g. `news:technology:hash`).
    YouTube ideas are matched against tracked channel niche keywords.
    """
    source_id = str(idea.get("source_video_id") or "")
    if source_id.startswith(("news:", "reddit:")):
        parts = source_id.split(":")
        if len(parts) >= 3 and parts[1]:
            return parts[1].replace("-", " ").strip() or "general"

    explicit = str(idea.get("niche") or "").strip()
    if explicit:
        return explicit

    haystack = _tokens(_idea_text(idea))
    best_niche, best_score = "general", 0
    for channel in channels:
        niche = str(channel.get("niche") or "").strip()
        if not niche:
            continue
        score = len(haystack & _tokens(niche))
        if score > best_score:
            best_niche, best_score = niche, score
    return best_niche


class Brain:
    """Repository over `brain_memory`."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.client = db.client
        self._warned = False

    def _warn(self, exc: Exception) -> None:
        if not self._warned:
            self._warned = True
            log.warning(
                "Central Brain tables unavailable (%s). Run supabase/migration_v2.sql "
                "to enable duplicate memory and hook guidance.",
                exc,
            )

    def find_memory(self, topic_hash_value: str) -> dict[str, Any] | None:
        try:
            rows = (
                self.client.table("brain_memory")
                .select("*")
                .eq("topic_hash", topic_hash_value)
                .limit(1)
                .execute()
                .data
                or []
            )
            return rows[0] if rows else None
        except Exception as exc:
            self._warn(exc)
            return None

    def find_duplicate(self, title: str, niche: str | None = None) -> dict[str, Any] | None:
        return self.find_memory(topic_hash(title, niche))

    def top_hooks(self, niche: str, limit: int = 5) -> list[dict[str, Any]]:
        try:
            rows = (
                self.client.table("brain_memory")
                .select("winning_hook, topic_summary, performance_score, created_at, source_type")
                .eq("niche", niche)
                .order("performance_score", desc=True)
                .order("created_at", desc=True)
                .limit(max(limit * 3, 10))
                .execute()
                .data
                or []
            )
        except Exception as exc:
            self._warn(exc)
            return []
        return [row for row in rows if row.get("winning_hook")][:limit]

    def recent_topics(self, niche: str, limit: int = 12) -> list[dict[str, Any]]:
        try:
            return (
                self.client.table("brain_memory")
                .select("topic_summary, winning_hook, performance_score, source_type, created_at")
                .eq("niche", niche)
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
                .data
                or []
            )
        except Exception as exc:
            self._warn(exc)
            return []

    def context_for(
        self,
        niche: str,
        title: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Build the prompt context for the LLM writer."""
        duplicate = self.find_duplicate(title, niche) if title else None
        hooks = self.top_hooks(niche, limit=limit)
        recent = self.recent_topics(niche, limit=12)
        return {
            "duplicate": duplicate,
            "winning_hooks": [row.get("winning_hook") for row in hooks],
            "avoid_topics": [row.get("topic_summary") for row in recent],
        }

    def remember(
        self,
        niche: str,
        topic_summary: str,
        winning_hook: str | None,
        source_type: str = "youtube",
        performance_score: int = 0,
        topic_hash_value: str | None = None,
    ) -> dict[str, Any] | None:
        """Persist one produced concept. Existing topics are not overwritten."""
        hash_value = topic_hash_value or topic_hash(topic_summary, niche)
        existing = self.find_memory(hash_value)
        if existing:
            return existing

        payload = {
            "niche": niche or "general",
            "topic_hash": hash_value,
            "topic_summary": " ".join((topic_summary or "Untitled").split())[:500],
            "winning_hook": (winning_hook or "")[:500] or None,
            "source_type": source_type if source_type in {"youtube", "news", "reddit"} else "youtube",
            "performance_score": max(0, min(int(performance_score or 0), 100)),
        }
        try:
            rows = self.client.table("brain_memory").insert(payload).execute().data
            log.info("Brain remembered topic: %s", payload["topic_summary"][:70])
            return rows[0] if rows else None
        except Exception as exc:
            # Unique race with another worker: fetch the winning row.
            existing = self.find_memory(hash_value)
            if existing:
                return existing
            self._warn(exc)
            return None

    def update_performance(self, topic_hash_value: str, score: int) -> None:
        if not topic_hash_value:
            return
        try:
            self.client.table("brain_memory").update(
                {"performance_score": max(0, min(int(score), 100))}
            ).eq("topic_hash", topic_hash_value).execute()
        except Exception as exc:
            self._warn(exc)


__all__ = [
    "Brain", "topic_hash", "normalize_topic", "infer_niche",
]

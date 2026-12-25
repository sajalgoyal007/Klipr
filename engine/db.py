"""Thin, typed wrapper around Supabase for the Klipr engine.

Only the service role key is used (server-side). All schema access is funneled
through this module so the pipeline stages stay free of SQL/PostgREST details.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from supabase import Client, create_client

from config import CFG, Config
from utils import truncate, utc_now

log = logging.getLogger("klipr.db")

DEFAULT_SETTINGS: dict[str, Any] = {
    "id": 1,
    "mode": "autopilot",
    "daily_limit": 3,
    "auto_publish": True,
    "v2_auto_publish": False,
    "posting_slots": ["00:00", "03:00", "06:00", "09:00", "12:00", "15:00", "18:00", "21:00"],
    "youtube_connected": False,
    "youtube_tokens": {},
    "video_mode": "cinematic",
}

DRAFT_BUCKET = "klipr-renders"

# Migration_v10 adds real `metadata` JSONB columns. Until that migration is
# applied, V2 audit data is embedded in existing text columns so a cloud draft
# never silently loses its writer/reviewer/fact provenance.
_METADATA_MARKER = "[[KLIPR_V2_METADATA:"
_METADATA_SUFFIX = "]]"
_V2_TAG_PREFIX = "v2:"


def _embed_metadata(text: str, metadata: dict[str, Any]) -> str:
    if not metadata:
        return text
    blob = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"), default=str)
    base = _strip_metadata(text)
    return f"{base}\n\n{_METADATA_MARKER}{blob}{_METADATA_SUFFIX}" if base else (
        f"{_METADATA_MARKER}{blob}{_METADATA_SUFFIX}"
    )


def _extract_metadata(text: str) -> dict[str, Any]:
    raw = str(text or "")
    match = re.search(
        re.escape(_METADATA_MARKER) + r"(.*?)" + re.escape(_METADATA_SUFFIX),
        raw,
        flags=re.S,
    )
    if not match:
        return {}
    try:
        value = json.loads(match.group(1))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _strip_metadata(text: str) -> str:
    return re.sub(
        r"\s*" + re.escape(_METADATA_MARKER) + r".*?" + re.escape(_METADATA_SUFFIX),
        "",
        str(text or ""),
        flags=re.S,
    ).rstrip()


def _metadata_tags(metadata: dict[str, Any], status: str | None = None) -> list[str]:
    tags: list[str] = ["v2:metadata=" + json.dumps(metadata, ensure_ascii=False, separators=(",", ":"), default=str)]
    for key in ("pipeline", "writer_model", "reviewer_model", "qa_mode", "qa_score"):
        if key in metadata:
            tags.append(f"{_V2_TAG_PREFIX}{key}={metadata[key]}")
    if status:
        tags.append(f"{_V2_TAG_PREFIX}status={status}")
    return tags


def _tags_metadata(tags: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for tag in tags or []:
        text = str(tag)
        if not text.startswith(_V2_TAG_PREFIX) or "=" not in text:
            continue
        key, value = text[len(_V2_TAG_PREFIX):].split("=", 1)
        if key == "metadata":
            try:
                data = json.loads(value)
                if isinstance(data, dict):
                    metadata.update(data)
            except ValueError:
                pass
            continue
        metadata[key.strip()] = value.strip()
    return metadata


def _normalize_row(row: dict[str, Any], *, from_idea: bool = False) -> dict[str, Any]:
    """Expose embedded V2 metadata through the same shape as migration_v10 rows."""
    result = dict(row)
    embedded = _extract_metadata(result.get("transcript") if from_idea else "")
    script_metadata = {} if from_idea else _extract_metadata(result.get("script"))
    tags = _tags_metadata(result.get("tags"))
    metadata = {**embedded, **script_metadata, **tags, **(result.get("metadata") or {})}
    if metadata:
        result["metadata"] = metadata
    if script_metadata:
        result["script"] = _strip_metadata(result.get("script"))
    if from_idea and metadata.get("v2_pipeline"):
        result["video_mode"] = str(metadata["v2_pipeline"])
    if not from_idea:
        if metadata.get("pipeline"):
            result["video_mode"] = str(metadata["pipeline"])
        if metadata.get("status"):
            result["status"] = str(metadata["status"])
    return result


# --------------------------------------------------------------------- topic dedup
# Posted/completed topics are fingerprinted by story-bank ID, normalized title,
# and distinctive key entities (including Hindi/English aliases). This keeps
# autopilot from ever re-producing a Short on an already-posted topic.
_TOPIC_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "over", "under",
    "about", "after", "before", "between", "during", "through", "against", "were",
    "been", "being", "have", "has", "had", "does", "did", "will", "would", "could",
    "should", "what", "when", "where", "which", "who", "whom", "whose", "why", "how",
    "its", "his", "her", "their", "our", "your", "they", "them", "she", "him", "you",
    "new", "old", "first", "last", "one", "two", "top", "most", "very", "real",
    "story", "tales", "tale", "history", "mystery", "mysteries", "viral", "video",
    "shorts", "india", "indian", "indias", " broke", "known", "unknown", "solved",
    "unsolved", "explained", "reaction", "make", "made", "built", "ever", "never",
    "can", "not", "all", "now", "out", "off", "just", "like", "more", "than", "year",
    "years", "day", "days", "city", "town", "village", "place", "thing", "things",
    "para", "aur", "ki", "ke", "ka", "ko", "mein", "se", "ne", "hai", "hain",
    "था", "थी", "थे", "हुआ", "हुई", "हुए", "और", "यह", "ये", "वह", "वो", "इस", "उस",
    "एक", "दो", "पर", "से", "तक", "लिए", "किया", "किराया", "सिर्फ", "बिल्कुल", "कैसे",
    "कहानी", "कहानियाँ", "रहस्य", "वीडियो", "शॉर्ट्स", "भारत", "भारतीय", "साथ", "दोनों",
})

_TOPIC_ALIASES: tuple[tuple[str, str], ...] = (
    # English <-> Hindi entity aliases covering posted/completed topics.
    (r"\bisro\b|इसरो", "isro"),
    (r"\bapple\b|ऐपल|एप्पल", "apple"),
    (r"bullock[\s\-]*cart|बैलगाड़ी|बैलगाडी", "bullock_cart"),
    (r"\bsatellite\b|सैटेलाइट|उपग्रह", "satellite"),
    (r"\bantenna\b|एंटीना", "antenna"),
    (r"non[\s\-]*magnetic|चुंबकीय", "magnetic"),
    (r"\bchandrayaan\b|चंद्रयान", "chandrayaan"),
    (r"\blonar\b|लोणार", "lonar"),
    (r"\broopkund\b|रूपकुंड", "roopkund"),
    (r"\bkuldhara\b|कुलधारा", "kuldhara"),
    (r"\biron pillar\b|लोह स्तंभ|लौह स्तंभ", "iron_pillar"),
    (r"\bdelhi\b|दिल्ली", "delhi"),
    (r"\bdholavira\b|धोलावीरा", "dholavira"),
    (r"\bkonark\b|कोणार्क", "konark"),
    (r"\bchand baori\b|चाँद बाओरी|चंद बाओरी", "chand_baori"),
)

_DEVANAGARI_MATRAS = re.compile(r"[\u093e-\u094c\u094d\u093c\u0902\u0903\u094e-\u0951]")


def _canonical_story_key(value: Any) -> str:
    """Normalize a story field for exact canonical_topic/claim/payoff dedup."""
    text = str(value or "").lower()
    text = _DEVANAGARI_MATRAS.sub("", text)
    text = re.sub(r"[\W_]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _story_identity_parts(row: dict[str, Any]) -> tuple[str, str, str]:
    """Derive normalized (canonical_topic, central_claim, payoff) from a row."""
    data = row if isinstance(row, dict) else {}
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    packet = metadata.get("fact_packet") if isinstance(metadata.get("fact_packet"), dict) else {}
    facts = packet.get("facts") or packet.get("claims") or []
    first_fact = facts[0] if facts and isinstance(facts[0], dict) else {}
    script = str(data.get("script") or "")
    topic = (
        data.get("canonical_topic")
        or metadata.get("canonical_topic")
        or packet.get("topic")
        or data.get("topic")
        or data.get("title")
        or ""
    )
    claim = (
        data.get("central_claim")
        or metadata.get("central_claim")
        or first_fact.get("statement")
        or metadata.get("hook_line")
        or (script.split("।")[0] if script else "")
    )
    payoff = (
        data.get("payoff")
        or metadata.get("payoff")
        or (script[-160:] if script else "")
        or metadata.get("hook_headline")
        or ""
    )
    return (
        _canonical_story_key(topic)[:160],
        _canonical_story_key(claim)[:160],
        _canonical_story_key(payoff)[:160],
    )


def _story_identity_key(row: dict[str, Any]) -> str:
    """Fingerprint the normalized canonical_topic + central_claim + payoff triple."""
    topic, claim, payoff = _story_identity_parts(row)
    if not any((topic, claim, payoff)):
        return ""
    canonical_topic = " ".join(sorted(topic_concepts(topic))[:8]) or topic
    payload = "|".join((canonical_topic, claim, payoff))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


_SOURCE_ID_NAMESPACE = {
    "wikipedia", "youtube", "reddit", "rss", "news", "hindustan", "google", "web",
    "fresh", "new", "v2",
}


def _normalize_topic_id(value: Any) -> str:
    """Collapse scout suffixes (`<bank_id>_fresh_<ts>`) to the base topic ID."""
    text = str(value or "").strip().lower()
    text = re.sub(r"_(?:fresh|new|v2)_\d+$", "", text)
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _source_id_concept_text(value: Any) -> str:
    """Extract topic-bearing slug text from a source_video_id without namespace noise.

    Keeps exact source_video_id matching separate (via _normalize_topic_id) while
    preventing provider/date prefixes like ``wikipedia:wikipedia:1225:1968:`` from
    polluting topic_concepts() and causing cross-topic false collisions.
    """
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    tokens = re.findall(r"[a-z0-9]+|[\u0900-\u097f]+", raw)
    kept: list[str] = []
    for token in tokens:
        if token in _SOURCE_ID_NAMESPACE:
            continue
        # Drop pure numeric namespace/date shards (e.g. 1225, 1968, 20241225).
        if token.isdigit():
            continue
        if len(token) < 3:
            continue
        kept.append(token)
    # If stripping removed everything (unlikely), fall back to normalized id.
    return " ".join(kept) if kept else ""


def _title_norm(value: Any) -> str:
    text = str(value or "").lower()
    text = re.sub(r"[#\[\]{}()\"',.:;!?/\\|]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def topic_concepts(value: Any) -> set[str]:
    """Key-entity fingerprint for a title / fact-packet topic / transcript."""
    raw = str(value or "").lower()
    if not raw.strip():
        return set()
    concepts: set[str] = set()
    for pattern, canonical in _TOPIC_ALIASES:
        if re.search(pattern, raw):
            concepts.add(canonical)
            raw = re.sub(pattern, " ", raw)
    tokens: list[str] = []
    for token in re.findall(r"[a-z0-9]+|[\u0900-\u097f]+", raw):
        if re.match(r"[\u0900-\u097f]", token):
            token = _DEVANAGARI_MATRAS.sub("", token)
        if len(token) < 3 or token.isdigit() or token in _TOPIC_STOPWORDS:
            continue
        tokens.append(token)
        concepts.add(token)
    for left, right in zip(tokens, tokens[1:]):
        concepts.add(f"{left}_{right}")
    return concepts


def _topics_collide(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Compare story-bank ID, canonical story key, normalized title and entities."""
    id_a, id_b = a.get("id") or "", b.get("id") or ""
    if id_a and id_a == id_b:
        return True
    key_a, key_b = a.get("story_key") or "", b.get("story_key") or ""
    if key_a and key_a == key_b:
        return True
    title_a, title_b = _title_norm(a.get("title")), _title_norm(b.get("title"))
    if title_a and title_a == title_b:
        return True
    concepts_a, concepts_b = a.get("concepts") or set(), b.get("concepts") or set()
    shared = concepts_a & concepts_b
    if not shared:
        return False
    # A multi-word canonical concept (e.g. bullock_cart) plus another shared
    # entity, or two distinctive single entities, identifies the same topic.
    multi = {c for c in shared if "_" in c}
    if multi and len(shared) >= 2:
        return True
    singles = shared - multi
    if len(singles) >= 2:
        single_a = {c for c in concepts_a if "_" not in c}
        single_b = {c for c in concepts_b if "_" not in c}
        denom = max(1, len(single_a | single_b))
        if len(singles) / denom >= 0.3:
            return True
    return False


def _fingerprint(row: dict[str, Any]) -> dict[str, Any]:
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    packet = metadata.get("fact_packet") if isinstance(metadata.get("fact_packet"), dict) else {}
    parts = [
        row.get("title"),
        _source_id_concept_text(row.get("source_video_id")),
        row.get("canonical_topic"),
        row.get("central_claim"),
        row.get("payoff"),
        packet.get("topic"),
        " ".join(str(term) for term in (packet.get("hook_terms") or [])),
    ]
    if not packet and row.get("transcript"):
        parts.append(str(row["transcript"])[:500])
    return {
        "id": _normalize_topic_id(row.get("source_video_id")),
        "title": _title_norm(row.get("title")),
        "concepts": topic_concepts(" ".join(str(p or "") for p in parts)),
        "story_key": _story_identity_key(row),
    }


class Database:
    """Small repository layer over the four Klipr tables + storage."""

    def __init__(self, config: Config = CFG) -> None:
        config.require_supabase()
        self.cfg = config
        self.client: Client = create_client(config.supabase_url, config.supabase_service_key)

    # ------------------------------------------------------------------ settings
    def get_settings(self) -> dict[str, Any]:
        rows = self.client.table("settings").select("*").eq("id", 1).limit(1).execute().data
        if not rows:
            inserted = self.client.table("settings").insert({"id": 1}).execute().data
            return {**DEFAULT_SETTINGS, **(inserted[0] if inserted else {})}
        return {**DEFAULT_SETTINGS, **rows[0]}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "mode", "daily_limit", "posting_slots", "youtube_connected",
            "youtube_tokens", "video_mode", "auto_publish", "v2_auto_publish",
        }
        clean = {k: v for k, v in patch.items() if k in allowed}
        if clean:
            try:
                self.client.table("settings").update(clean).eq("id", 1).execute()
            except Exception as exc:
                # Older databases may not have migration_v4 yet; keep the rest of
                # the settings write working instead of failing the whole update.
                message = str(exc).lower()
                retried = False
                for optional in ("v2_auto_publish", "video_mode"):
                    if optional in message and optional in clean:
                        clean.pop(optional, None)
                        retried = True
                if retried:
                    if clean:
                        self.client.table("settings").update(clean).eq("id", 1).execute()
                else:
                    raise
        return self.get_settings()

    # ------------------------------------------------------------------ channels
    def get_active_channels(self) -> list[dict[str, Any]]:
        return (
            self.client.table("channels_to_watch")
            .select("*")
            .eq("active", True)
            .order("created_at")
            .execute()
            .data
            or []
        )

    def get_channels(self) -> list[dict[str, Any]]:
        return (
            self.client.table("channels_to_watch")
            .select("*")
            .order("created_at", desc=True)
            .execute()
            .data
            or []
        )

    def add_channel(
        self,
        channel_id: str,
        channel_name: str | None = None,
        niche: str | None = None,
        avg_views: int | None = None,
    ) -> dict[str, Any]:
        payload = {
            "channel_id": channel_id.strip(),
            "channel_name": (channel_name or "").strip() or None,
            "niche": (niche or "").strip() or None,
            "avg_views": int(avg_views or self.cfg.fallback_avg_views),
            "active": True,
        }
        return (
            self.client.table("channels_to_watch")
            .upsert(payload, on_conflict="channel_id")
            .execute()
            .data[0]
        )

    def set_channel_active(self, channel_row_id: int, active: bool) -> None:
        self.client.table("channels_to_watch").update({"active": active}).eq(
            "id", channel_row_id
        ).execute()

    def delete_channel(self, channel_row_id: int) -> None:
        self.client.table("channels_to_watch").delete().eq("id", channel_row_id).execute()

    # --------------------------------------------------------------------- ideas
    def existing_source_ids(self, video_ids: Iterable[str]) -> set[str]:
        ids = list(dict.fromkeys(video_ids))
        found: set[str] = set()
        for start in range(0, len(ids), 100):
            chunk = ids[start : start + 100]
            rows = (
                self.client.table("viral_ideas")
                .select("source_video_id")
                .in_("source_video_id", chunk)
                .execute()
                .data
                or []
            )
            found.update(row["source_video_id"] for row in rows)
        return found

    def posted_topic_fingerprints(self, *, exclude_idea_id: int | None = None) -> list[dict[str, Any]]:
        """Fingerprints of ALL posted drafts and completed ideas.

        Posted draft rows are included directly (their Hindi titles are often
        different from the English idea title), and their linked idea rows are
        included too so story-bank IDs and fact-packet entities are checked.
        """
        posted = (
            self.client.table("drafts")
            .select("id,idea_id,title,metadata,script,tags")
            .eq("status", "posted")
            .limit(500)
            .execute()
            .data
            or []
        )
        completed = (
            self.client.table("viral_ideas")
            .select("id,source_video_id,title,transcript,metadata")
            .eq("status", "completed")
            .limit(2000)
            .execute()
            .data
            or []
        )
        if exclude_idea_id is not None:
            posted = [row for row in posted if int(row.get("idea_id") or 0) != int(exclude_idea_id)]
            completed = [row for row in completed if int(row.get("id") or 0) != int(exclude_idea_id)]
        seen_ids = {row.get("id") for row in completed}
        linked_ids = [
            int(row["idea_id"])
            for row in posted
            if row.get("idea_id") and int(row["idea_id"]) not in seen_ids
        ]
        if linked_ids:
            linked = (
                self.client.table("viral_ideas")
                .select("id,source_video_id,title,transcript,metadata")
                .in_("id", linked_ids)
                .limit(500)
                .execute()
                .data
                or []
            )
            if exclude_idea_id is not None:
                linked = [row for row in linked if int(row.get("id") or 0) != int(exclude_idea_id)]
            completed.extend(linked)

        fingerprints: list[dict[str, Any]] = []
        for row in posted:
            normalized = _normalize_row(row)
            metadata = normalized.get("metadata") if isinstance(normalized.get("metadata"), dict) else {}
            packet = metadata.get("fact_packet") if isinstance(metadata.get("fact_packet"), dict) else {}
            parts = [
                normalized.get("title"),
                normalized.get("canonical_topic"),
                normalized.get("central_claim"),
                normalized.get("payoff"),
                packet.get("topic"),
                " ".join(str(term) for term in (packet.get("hook_terms") or [])),
            ]
            fingerprints.append({
                "id": "",
                "title": _title_norm(normalized.get("title")),
                "concepts": topic_concepts(" ".join(str(p or "") for p in parts)),
                "story_key": _story_identity_key(normalized),
            })
        for row in completed:
            fingerprints.append(_fingerprint(_normalize_row(row, from_idea=True)))
        return fingerprints

    def is_posted_topic(
        self,
        candidate: dict[str, Any] | str,
        fingerprints: list[dict[str, Any]] | None = None,
        *,
        exclude_idea_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Return the colliding posted/completed topic, or None when fresh."""
        target = _fingerprint(candidate if isinstance(candidate, dict) else {"title": candidate})
        if not target["id"] and not target["title"] and not target["concepts"]:
            return None
        source = fingerprints if fingerprints is not None else self.posted_topic_fingerprints(exclude_idea_id=exclude_idea_id)
        for existing in source:
            if _topics_collide(target, existing):
                return existing
        return None

    def insert_idea(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Insert an idea, degrading safely on databases missing V2 columns.

        migration_v10 adds `metadata` and widens the mode/source constraints.
        Until it is applied, provenance is embedded in `transcript` and the
        legacy enum values are stored instead, so the V2 path still works.
        """
        work = dict(payload)
        for _attempt in range(6):
            try:
                rows = self.client.table("viral_ideas").insert(work).execute().data
                return _normalize_row(rows[0], from_idea=True) if rows else None
            except Exception as exc:  # unique violation = already tracked
                message = str(exc).lower()
                changed = False
                if "metadata" in message and "metadata" in work:
                    metadata = work.pop("metadata") or {}
                    work["transcript"] = _embed_metadata(work.get("transcript"), metadata)
                    changed = True
                if (
                    "video_mode" in message
                    and str(work.get("video_mode") or "").lower() == "cinematic_story"
                ):
                    metadata = {
                        **_extract_metadata(work.get("transcript")),
                        **(work.pop("metadata", {}) or {}),
                    }
                    metadata["v2_pipeline"] = "cinematic_story"
                    work["video_mode"] = "cinematic"
                    work["transcript"] = _embed_metadata(work.get("transcript"), metadata)
                    changed = True
                if (
                    "source_type" in message
                    and str(work.get("source_type") or "") in {"story_bank", "hindustan", "wikipedia"}
                ):
                    work["source_type"] = "news"
                    changed = True
                if "story_score" in message and "story_score" in work:
                    work.pop("story_score", None)
                    changed = True
                if not changed:
                    log.info(
                        "Idea %s not inserted (%s)",
                        payload.get("source_video_id"), exc,
                    )
                    return None
        return None

    def get_queued_ideas(self, limit: int = 1) -> list[dict[str, Any]]:
        return (
            self.client.table("viral_ideas")
            .select("*")
            .eq("status", "queued")
            .order("created_at")
            .limit(limit)
            .execute()
            .data
            or []
        )

    def get_top_queued_ideas(self, limit: int = 1, pool: int = 300) -> list[dict[str, Any]]:
        """Return queued ideas ranked by story score, then velocity.

        Sorting happens in Python so it also works before migration_v3 adds the
        `story_score` column (rows without it simply fall back to velocity).
        """
        rows = self.get_queued_ideas(limit=max(limit, pool))
        rows.sort(
            key=lambda row: (
                int(row.get("story_score") or 0),
                float(row.get("velocity_multiplier") or 0),
            ),
            reverse=True,
        )
        return rows[:limit]

    def get_idea(self, idea_id: int) -> dict[str, Any] | None:
        rows = (
            self.client.table("viral_ideas").select("*").eq("id", idea_id).limit(1).execute().data
        )
        return _normalize_row(rows[0], from_idea=True) if rows else None

    def set_idea_status(self, idea_id: int, status: str) -> None:
        self.client.table("viral_ideas").update({"status": status}).eq("id", idea_id).execute()

    def skip_idea(self, idea_id: int, reason: str | None = None) -> None:
        """Mark an idea as skipped with an optional human-readable reason."""
        patch: dict[str, Any] = {"status": "skipped"}
        if reason:
            patch["skip_reason"] = reason
        try:
            self.client.table("viral_ideas").update(patch).eq("id", idea_id).execute()
        except Exception as exc:
            # skip_reason only exists after migration_v2.sql; keep status working.
            log.warning("Could not record skip reason (%s) — retrying status only", exc)
            self.client.table("viral_ideas").update({"status": "skipped"}).eq(
                "id", idea_id
            ).execute()

    def fail_idea(self, idea_id: int, reason: str, *, retryable: bool = True) -> None:
        """Record a runtime failure without hiding the reason."""
        reason = truncate(str(reason or "Runtime failure"), 500)
        patch: dict[str, Any] = {"status": "queued" if retryable else "skipped", "skip_reason": reason}
        try:
            self.client.table("viral_ideas").update(patch).eq("id", idea_id).execute()
        except Exception as exc:
            log.warning("Could not record failure reason (%s) — retrying status only", exc)
            self.client.table("viral_ideas").update({"status": patch["status"]}).eq("id", idea_id).execute()

    def get_ideas(self, limit: int = 60) -> list[dict[str, Any]]:
        return (
            self.client.table("viral_ideas")
            .select("*")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
            .data
            or []
        )

    # -------------------------------------------------------------------- drafts
    def create_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Insert a draft, degrading safely on pre-v10 databases.

        Provenance is mirrored into `tags` when the JSONB column is absent, and
        review-only status/mode are encoded the same way when the old CHECK
        constraints are still installed.
        """
        work = dict(payload)
        for _attempt in range(6):
            try:
                rows = self.client.table("drafts").insert(work).execute().data
                return _normalize_row(rows[0]) if rows else {}
            except Exception as exc:
                message = str(exc).lower()
                changed = False
                if "metadata" in message and "metadata" in work:
                    metadata = work.pop("metadata") or {}
                    # Keep provenance without writing the full JSON blob as a
                    # public tag. Old rows with v2:metadata= are still readable.
                    compact = [
                        tag for tag in _metadata_tags(metadata)
                        if not str(tag).startswith("v2:metadata=")
                    ]
                    work["tags"] = list(dict.fromkeys(
                        list(work.get("tags") or []) + compact
                    ))
                    work["script"] = _embed_metadata(work.get("script") or "", metadata)
                    changed = True
                if (
                    "video_mode" in message
                    and str(work.get("video_mode") or "").lower() == "cinematic_story"
                ):
                    work["video_mode"] = "cinematic"
                    work["tags"] = list(dict.fromkeys(
                        list(work.get("tags") or []) + [f"{_V2_TAG_PREFIX}pipeline=cinematic_story"]
                    ))
                    changed = True
                if "status" in message and str(work.get("status") or "") == "review":
                    work["status"] = "waiting_ok"
                    work["scheduled_for"] = None
                    work["tags"] = list(dict.fromkeys(
                        list(work.get("tags") or []) + [f"{_V2_TAG_PREFIX}status=review"]
                    ))
                    changed = True
                if not changed:
                    raise
        return {}

    def count_drafts_since(self, since_iso: str) -> int:
        response = (
            self.client.table("drafts")
            .select("id", count="exact")
            .gte("created_at", since_iso)
            .execute()
        )
        return int(response.count or 0)

    def count_drafts_today(self) -> int:
        start = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)
        response = self.client.table("drafts").select("id", count="exact").gte(
            "created_at", start.isoformat()).neq("status", "rejected").execute()
        return int(response.count or 0)

    def daily_limit(self) -> int:
        # Free-tier safe cap: Cloudflare Workers AI 10k neurons/day and Groq 100 RPD.
        # Default 3 videos/day; DB setting can lower/raise but never above safe max.
        safe_max = 3
        raw = self.get_settings().get("daily_limit")
        try:
            db_limit = int(raw if raw is not None else safe_max)
        except Exception:
            db_limit = safe_max
        cfg_limit = int(getattr(self.cfg, "daily_video_limit", safe_max) or safe_max)
        return max(1, min(safe_max, db_limit, cfg_limit))

    def claim_idea(self, idea_id: int, job_id: str) -> bool:
        return self.client.rpc("claim_studio_idea", {
            "p_idea_id": idea_id, "p_job_id": job_id, "p_limit": self.daily_limit(),
        }).execute().data is True

    def _has_deliverable_draft(self, idea_id: int) -> bool:
        rows = (
            self.client.table("drafts")
            .select("id")
            .eq("idea_id", idea_id)
            .in_("status", ["review", "approved", "scheduled", "posted", "waiting_ok"])
            .limit(1)
            .execute()
            .data
            or []
        )
        return bool(rows)

    def recover_job(self, job_id: str) -> None:
        rows = (
            self.client.table("viral_ideas")
            .select("id")
            .eq("status", "processing")
            .eq("processing_job_id", job_id)
            .execute()
            .data
            or []
        )
        for row in rows:
            status = "completed" if self._has_deliverable_draft(int(row["id"])) else "queued"
            self.client.table("viral_ideas").update({
                "status": status, "processing_job_id": None, "processing_started_at": None,
            }).eq("id", row["id"]).eq("status", "processing").eq("processing_job_id", job_id).execute()

    def recover_stale_claims(self, stale_minutes: int = 25) -> int:
        """Release ghost `processing` locks left by interrupted/crashed jobs.

        A container redeploy can kill a render mid-flight without running the
        job's normal completion hook. After ``stale_minutes`` with no deliverable
        draft, return the idea to `queued` with an explicit skip_reason note so
        autopilot never gets stuck behind a ghost lock.
        """
        minutes = max(1, int(stale_minutes))
        cutoff = (utc_now() - timedelta(minutes=minutes)).isoformat()
        rows = self.client.table("viral_ideas").select("id,processing_job_id").eq("status", "processing").or_(
            f"processing_started_at.lt.{cutoff},and(processing_started_at.is.null,created_at.lt.{cutoff})"
        ).execute().data or []
        released = 0
        for row in rows:
            idea_id = int(row["id"])
            status = "completed" if self._has_deliverable_draft(idea_id) else "queued"
            patch = {
                "status": status,
                "processing_job_id": None,
                "processing_started_at": None,
            }
            if status == "queued":
                patch["skip_reason"] = (
                    f"stale_processing_lock_released: auto-released after {minutes}m "
                    "with no deliverable draft (interrupted job); returned to queued"
                )
            self.client.table("viral_ideas").update(patch).eq("id", idea_id).eq("status", "processing").execute()
            released += 1
        return released

    def release_all_processing(self) -> None:
        """Boot-time recovery: a restarted container owns no live jobs."""
        rows = self.client.table("viral_ideas").select("id").eq("status", "processing").execute().data or []
        for row in rows:
            status = "completed" if self._has_deliverable_draft(int(row["id"])) else "queued"
            self.client.table("viral_ideas").update({
                "status": status,
                "processing_job_id": None,
                "processing_started_at": None,
            }).eq("id", row["id"]).eq("status", "processing").execute()

    def get_drafts(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = (
            self.client.table("drafts")
            .select("*")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
            .data
            or []
        )
        return [_normalize_row(row) for row in rows]

    def get_scheduled_times(self, from_iso: str, to_iso: str) -> set[datetime]:
        """Timestamps already occupied by scheduled/approved/posted drafts."""
        rows = (
            self.client.table("drafts")
            .select("scheduled_for")
            .in_("status", ["scheduled", "approved", "posted"])
            .gte("scheduled_for", from_iso)
            .lte("scheduled_for", to_iso)
            .execute()
            .data
            or []
        )
        occupied: set[datetime] = set()
        for row in rows:
            value = row.get("scheduled_for")
            if not value:
                continue
            try:
                occupied.add(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
            except ValueError:
                continue
        return occupied

    def update_draft(self, draft_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
        rows = self.client.table("drafts").update(patch).eq("id", draft_id).execute().data
        return rows[0] if rows else None

    # ------------------------------------------------------------------- storage
    def upload_video(self, local_path: Path, object_path: str) -> str:
        """Upload an MP4 and return a URL usable by the dashboard."""
        buckets = self.client.storage.list_buckets()
        bucket = next((b for b in buckets if (b.get("id") if isinstance(b, dict) else b.id) == DRAFT_BUCKET), None)
        if bucket is None:
            try:
                self.client.storage.create_bucket(DRAFT_BUCKET, options={
                    "public": True, "allowed_mime_types": ["video/mp4"], "file_size_limit": 104857600,
                })
            except Exception:
                # A concurrent worker may have created it. Verify rather than
                # treating an unrelated permission/storage error as success.
                self.client.storage.get_bucket(DRAFT_BUCKET)
        elif not (bucket.get("public") if isinstance(bucket, dict) else bucket.public):
            self.client.storage.update_bucket(DRAFT_BUCKET, options={"public": True})
        with local_path.open("rb") as handle:
            payload = handle.read()

        # supabase-py/storage3 has changed file-option keys across versions.
        # Try modern, legacy, then bare uploads so the engine keeps working.
        options_variants: list[dict[str, Any]] = [
            {"content-type": "video/mp4", "upsert": "false"},
            {"contentType": "video/mp4", "upsert": "false"},
            {"upsert": "false"},
        ]
        last_error: Exception | None = None
        for options in options_variants:
            try:
                self.client.storage.from_(DRAFT_BUCKET).upload(
                    path=object_path, file=payload, file_options=options
                )
                last_error = None
                break
            except Exception as exc:  # APIError / TypeError depending on version
                last_error = exc
        if last_error is not None:
            raise RuntimeError(f"Supabase Storage upload failed: {last_error}") from last_error

        public_url = self.client.storage.from_(DRAFT_BUCKET).get_public_url(object_path)
        # supabase-py may return a dict in some versions; normalize to a string.
        if isinstance(public_url, dict):
            public_url = public_url.get("publicURL") or public_url.get("publicUrl") or ""
        return str(public_url)

    def signed_video_url(self, object_path: str, expires_in: int = 60 * 60 * 24 * 30) -> str:
        result = self.client.storage.from_(DRAFT_BUCKET).create_signed_url(object_path, expires_in)
        if isinstance(result, dict):
            return str(result.get("signedURL") or result.get("signedUrl") or "")
        return str(result)

    def cleanup_old_render_storage(self, retention_days: int = 14, limit: int = 50) -> dict[str, Any]:
        """Delete old rendered MP4s from Supabase Storage only.

        Safety rules:
        - only drafts with status == 'posted'
        - only when posted_at/published_at/created_at is older than retention_days
        - never deletes DB rows/scripts/tags/YouTube stats
        - only clears video_url or marks storage_cleaned_at
        """
        cutoff = (utc_now() - timedelta(days=max(1, int(retention_days)))).isoformat()
        result = {"checked": 0, "deleted": 0, "skipped": 0, "rss_pruned": 0, "cutoff": cutoff}
        # Keep controller_logs lean: V2_RSS checkpoints older than 7 days have
        # no post-restart diagnostic value once the render has finished.
        try:
            rss_cutoff = (utc_now() - timedelta(days=7)).isoformat()
            pruned = (
                self.client.table("controller_logs")
                .delete()
                .like("reason", "V2_RSS %")
                .lt("created_at", rss_cutoff)
                .execute()
            )
            result["rss_pruned"] = len(pruned.data or []) if isinstance(getattr(pruned, "data", None), list) else 0
        except Exception as exc:
            log.debug("V2_RSS checkpoint prune skipped: %s", exc)
        try:
            rows = (
                self.client.table("drafts")
                .select("id,status,video_url,created_at,posted_at,published_at,storage_cleaned_at")
                .eq("status", "posted")
                .limit(max(1, min(200, int(limit))))
                .execute()
                .data
                or []
            )
        except Exception:
            # schema-safe fallback when storage_cleaned_at column doesn't exist
            rows = (
                self.client.table("drafts")
                .select("id,status,video_url,created_at,posted_at,published_at")
                .eq("status", "posted")
                .limit(max(1, min(200, int(limit))))
                .execute()
                .data
                or []
            )
        for row in rows:
            result["checked"] += 1
            if not isinstance(row, dict):
                result["skipped"] += 1
                continue
            if str(row.get("status") or "").lower() != "posted":
                result["skipped"] += 1
                continue
            if row.get("storage_cleaned_at"):
                result["skipped"] += 1
                continue
            ts = row.get("posted_at") or row.get("published_at") or row.get("created_at")
            try:
                when = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            except Exception:
                result["skipped"] += 1
                continue
            if when > (utc_now() - timedelta(days=max(1, int(retention_days)))):
                result["skipped"] += 1
                continue
            video_url = str(row.get("video_url") or "").strip()
            if not video_url or DRAFT_BUCKET not in video_url or ".mp4" not in video_url.lower():
                result["skipped"] += 1
                continue
            # extract object path after bucket name
            marker = f"/{DRAFT_BUCKET}/"
            object_path = video_url.split(marker, 1)[-1].split("?", 1)[0].lstrip("/")
            if not object_path:
                result["skipped"] += 1
                continue
            try:
                self.client.storage.from_(DRAFT_BUCKET).remove([object_path])
            except Exception as exc:
                log.warning("Storage cleanup remove failed for draft %s: %s", row.get("id"), exc)
                result["skipped"] += 1
                continue
            patch = {"video_url": None}
            try:
                self.update_draft(int(row["id"]), {**patch, "storage_cleaned_at": utc_now().isoformat()})
            except Exception:
                # schema-safe fallback: clear video_url only
                try:
                    self.update_draft(int(row["id"]), patch)
                except Exception as exc:
                    log.warning("Storage cleanup DB update failed for draft %s: %s", row.get("id"), exc)
                    result["skipped"] += 1
                    continue
            result["deleted"] += 1
        return result


def next_posting_slot(slots: list[str], from_now=None) -> str:
    """Return the next ISO timestamp that matches a configured HH:MM slot (UTC).

    Slots are stored as plain local wall-clock strings. The engine interprets
    them as UTC for deterministic scheduling; the dashboard renders them in the
    viewer's locale. Keeping one canonical timezone avoids DST surprises.
    """
    now = from_now or utc_now()
    parsed: list[tuple[int, int]] = []
    for raw in slots or DEFAULT_SETTINGS["posting_slots"]:
        try:
            hour, minute = raw.strip().split(":")
            parsed.append((int(hour), int(minute)))
        except (ValueError, AttributeError):
            continue
    parsed = sorted({(h, m) for h, m in parsed if 0 <= h <= 23 and 0 <= m <= 59})
    if not parsed:
        parsed = [(10, 0)]

    candidates = []
    for day_offset in (0, 1):
        day = (now + timedelta(days=day_offset)).replace(microsecond=0)
        for hour, minute in parsed:
            candidate = day.replace(hour=hour, minute=minute, second=0)
            if candidate > now:
                candidates.append(candidate)
    return min(candidates).isoformat()

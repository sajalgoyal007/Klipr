"""Free data sources and media primitives.

Everything in this module is zero-cost:
  • YouTube RSS feeds          – no quota, no key
  • YouTube Data API v3        – free 10k/day quota (optional refinement)
  • yt-dlp                     – transcripts + metadata fallback
  • Pexels API                 – free stock video API (optional key)
  • Pollinations `turbo`       – free dark-cinematic AI scene images, no key
  • Wikimedia Commons          – free real photography, no key
  • Openverse                  – free openly-licensed photography, no key
  • edge-tts                   – free Microsoft neural voices, no key
  • faster-whisper             – local word-level timestamps, no API
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import re
import threading
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

import requests

from config import CFG, Config
from utils import parse_iso_duration, run_command

log = logging.getLogger("klipr.media")

USER_AGENT = "Klipr/1.0 (+https://github.com/klipr; automated shorts studio)"
ATOM = "http://www.w3.org/2005/Atom"
YT = "http://www.youtube.com/xml/schemas/2015"
MEDIA = "http://search.yahoo.com/mrss/"
NS = {"atom": ATOM, "yt": YT, "media": MEDIA}

_HTTP = requests.Session()
_HTTP.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})


# ---------------------------------------------------------------------------
# YouTube RSS (free, no quota)
# ---------------------------------------------------------------------------
def fetch_channel_feed(channel_id: str, timeout: int = 20) -> list[dict[str, Any]]:
    """Return the newest uploads for a channel from its public RSS feed."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    response = _HTTP.get(url, timeout=timeout)
    response.raise_for_status()
    root = ET.fromstring(response.content)

    feed_title = (root.findtext("atom:title", default="", namespaces=NS) or "").strip()
    entries: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", NS)[:15]:
        video_id = entry.findtext("yt:videoId", default="", namespaces=NS)
        if not video_id:
            continue
        statistics = entry.find("media:group/media:statistics", NS)
        thumbnail = entry.find("media:group/media:thumbnail", NS)
        entries.append(
            {
                "video_id": video_id,
                "title": (entry.findtext("atom:title", default="", namespaces=NS) or "").strip(),
                "published": entry.findtext("atom:published", default="", namespaces=NS),
                "views": int(statistics.get("views", 0)) if statistics is not None else 0,
                "thumbnail": thumbnail.get("url") if thumbnail is not None else None,
                "channel_title": feed_title,
                "url": f"https://www.youtube.com/watch?v={video_id}",
            }
        )
    return entries


# ---------------------------------------------------------------------------
# YouTube Data API v3 (optional, 1 unit per videos.list call)
# ---------------------------------------------------------------------------
def fetch_youtube_metadata(video_ids: list[str], config: Config = CFG) -> dict[str, dict[str, Any]]:
    """Batch-fetch snippet/statistics/contentDetails. Empty dict if no API key."""
    if not config.youtube_api_key or not video_ids:
        return {}
    result: dict[str, dict[str, Any]] = {}
    for start in range(0, len(video_ids), 50):
        chunk = video_ids[start : start + 50]
        try:
            response = _HTTP.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "part": "snippet,statistics,contentDetails",
                    "id": ",".join(chunk),
                    "key": config.youtube_api_key,
                    "maxResults": 50,
                },
                timeout=25,
            )
            response.raise_for_status()
            for item in response.json().get("items", []):
                snippet = item.get("snippet", {})
                stats = item.get("statistics", {})
                result[item["id"]] = {
                    "title": snippet.get("title", ""),
                    "description": snippet.get("description", ""),
                    "views": int(stats.get("viewCount", 0) or 0),
                    "duration_seconds": parse_iso_duration(
                        item.get("contentDetails", {}).get("duration")
                    ),
                }
        except requests.RequestException as exc:
            log.warning("YouTube Data API failed (%s); falling back to RSS/yt-dlp", exc)
    return result


def _published_ts(entry: dict[str, Any]) -> int:
    """Best-effort upload timestamp from a yt-dlp entry (0 when unknown)."""
    for key in ("timestamp", "release_timestamp"):
        try:
            value = int(entry.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    raw = str(entry.get("upload_date") or "")
    if len(raw) == 8 and raw.isdigit():
        import datetime as _dt

        try:
            return int(
                _dt.datetime.strptime(raw, "%Y%m%d")
                .replace(tzinfo=_dt.timezone.utc)
                .timestamp()
            )
        except ValueError:
            return 0
    return 0


_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _normalise_ytdlp_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Normalise one yt-dlp entry, keeping only playable video rows.

    Search/tab results sometimes include channel cards (24-char ``UC…`` ids),
    playlists or empty shelf rows. Those are not videos, so they are dropped
    before they can poison the spider's velocity pool.
    """
    video_id = str(entry.get("id") or "").strip()
    if not _VIDEO_ID_RE.fullmatch(video_id):
        return None
    duration = int(entry.get("duration") or 0)
    views = int(entry.get("view_count") or 0)
    if duration <= 0 and views <= 0:
        # Channel/playlist cards carry neither runtime nor view count.
        return None
    return {
        "video_id": video_id,
        "title": (entry.get("title") or "").strip(),
        "description": entry.get("description") or "",
        "views": views,
        "duration_seconds": duration,
        "channel_title": entry.get("channel") or entry.get("uploader") or "",
        "published_ts": _published_ts(entry),
        "url": entry.get("webpage_url")
        or entry.get("url")
        or f"https://www.youtube.com/watch?v={video_id}",
    }


def _ytdlp_flat(url: str, limit: int) -> list[dict[str, Any]]:
    try:
        from yt_dlp import YoutubeDL

        with YoutubeDL(
            {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": True,
                "playlistend": max(1, limit),
                "socket_timeout": 20,
            }
        ) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except Exception as exc:  # yt-dlp raises a zoo of exception types
        log.warning("yt-dlp flat extraction failed for %r: %s", url, exc)
        if "confirm" in str(exc).lower() and "bot" in str(exc).lower():
            raise
        return []

    results: list[dict[str, Any]] = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        normalised = _normalise_ytdlp_entry(entry)
        if normalised:
            results.append(normalised)
    return results


def fetch_ytdlp_info(video_id: str) -> dict[str, Any]:
    """Metadata-only yt-dlp lookup. Used for duration/view fallback + Shorts check."""
    try:
        from yt_dlp import YoutubeDL

        with YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                        "socket_timeout": 20}) as ydl:
            info = ydl.extract_info(
                f"https://www.youtube.com/watch?v={video_id}", download=False
            ) or {}
        normalised = _normalise_ytdlp_entry(info) or {}
        return {
            "title": normalised.get("title", ""),
            "description": normalised.get("description", ""),
            "views": int(normalised.get("views") or 0),
            "duration_seconds": int(normalised.get("duration_seconds") or 0),
            "channel_title": normalised.get("channel_title", ""),
            "published_ts": int(normalised.get("published_ts") or 0),
        }
    except Exception as exc:  # yt-dlp raises a zoo of exception types
        log.warning("yt-dlp metadata failed for %s: %s", video_id, exc)
        if "confirm" in str(exc).lower() and "bot" in str(exc).lower():
            raise
        return {}


def search_youtube(
    query: str,
    limit: int = 10,
    sort: str = "relevance",
) -> list[dict[str, Any]]:
    """Free yt-dlp YouTube search (no API key).

    ``sort="date"`` uses YouTube's "uploaded this week" results filter
    (``sp=EgIIAw%3D%3D``) so the spider sees the freshest uploads first —
    exactly the pool where breakout views/hour is measurable.
    """
    clean = " ".join((query or "").split())
    if not clean:
        return []
    limit = max(1, min(30, int(limit)))
    relevance_url = f"ytsearch{limit}:{clean}"
    if sort != "date":
        return _ytdlp_flat(relevance_url, limit)

    url = (
        "https://www.youtube.com/results?"
        f"search_query={quote_plus(clean)}&sp=EgIIAw%3D%3D"
    )
    dated = _ytdlp_flat(url, limit)
    if len(dated) >= 3:
        return dated

    # YouTube occasionally answers a narrow niche query with a channel card or
    # an empty shelf. Merge a relevance search so the spider still receives a
    # usable candidate pool instead of silently returning nothing.
    merged = {entry["video_id"]: entry for entry in dated}
    for entry in _ytdlp_flat(relevance_url, limit):
        merged.setdefault(entry["video_id"], entry)
    return list(merged.values())[:limit]


def fetch_youtube_trending(
    region: str = "IN",
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Free YouTube trending feed, with a date-sorted search fallback."""
    region = (region or "IN").strip().upper()[:2] or "IN"
    url = f"https://www.youtube.com/feed/trending?gl={region}&hl=en"
    entries = _ytdlp_flat(url, limit)
    if entries:
        return entries[:limit]
    return search_youtube("trending shorts India", limit=limit, sort="date")


def looks_like_short(title: str, description: str, duration_seconds: int) -> bool:
    if duration_seconds and duration_seconds <= 183:
        return True
    haystack = f"{title}\n{description}".lower()
    return "#shorts" in haystack or "#short" in haystack


# ---------------------------------------------------------------------------
# Transcript extraction with yt-dlp (free)
# ---------------------------------------------------------------------------
_TAG_RE = re.compile(r"<[^>]+>")
_VTT_TIME_RE = re.compile(r"^\d{1,2}:\d{2}:\d{2}\.\d{3}\s+-->")
_DEDUPE_RE = re.compile(r"\s+")


def _clean_vtt(raw: str) -> str:
    lines: list[str] = []
    for line in raw.splitlines():
        text = line.strip()
        if (not text or text.startswith(("WEBVTT", "NOTE", "Kind:", "Language:"))
                or _VTT_TIME_RE.match(text) or text.startswith("{")):
            continue
        if "-->" in text:
            continue
        text = html.unescape(_TAG_RE.sub("", text))
        text = _DEDUPE_RE.sub(" ", text).strip()
        if not text:
            continue
        # Auto-captions repeat the previous line as they roll; skip exact repeats.
        if lines and (text == lines[-1] or text in lines[-1]):
            continue
        lines.append(text)
    transcript = " ".join(lines)
    return _DEDUPE_RE.sub(" ", transcript).strip()


def fetch_transcript(video_id: str, workdir: Path, config: Config = CFG) -> str:
    """Download auto/manual English captions via yt-dlp and flatten to plain text."""
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        from yt_dlp import YoutubeDL

        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["en", "en-US", "en-orig", "en-GB"],
            "subtitlesformat": "vtt",
            "outtmpl": str(workdir / f"{video_id}.%(ext)s"),
            "socket_timeout": 25,
            "retries": 2,
        }
        with YoutubeDL(options) as ydl:
            ydl.download([f"https://www.youtube.com/watch?v={video_id}"])

        candidates = sorted(workdir.glob(f"{video_id}*.vtt"))
        for candidate in candidates:
            transcript = _clean_vtt(candidate.read_text(encoding="utf-8", errors="replace"))
            if len(transcript) > 40:
                return transcript[:6000]
    except Exception as exc:
        log.warning("yt-dlp subtitles failed for %s: %s", video_id, exc)
        if "confirm" in str(exc).lower() and "bot" in str(exc).lower():
            raise

    # Optional fallback if the user happens to have youtube-transcript-api installed.
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        chunks = YouTubeTranscriptApi.get_transcript(video_id, languages=["en", "en-US"])
        return " ".join(chunk.get("text", "") for chunk in chunks)[:6000]
    except Exception:
        log.info("No transcript available for %s", video_id)
        return ""


# ---------------------------------------------------------------------------
# Pexels stock video (free API, portrait only)
# ---------------------------------------------------------------------------
def search_pexels_clips(
    keywords: str,
    destination: Path,
    index: int,
    per_page: int = 6,
    config: Config = CFG,
    used_urls: set[str] | None = None,
) -> Path | None:
    """Download the best-matching vertical clip for a scene keyword string."""
    if not config.pexels_api_key:
        return None
    destination.mkdir(parents=True, exist_ok=True)
    used_urls = used_urls if used_urls is not None else set()
    query = " ".join((keywords or "").split()[:6])
    try:
        response = _HTTP.get(
            "https://api.pexels.com/videos/search",
            params={"query": query, "orientation": "portrait", "per_page": per_page,
                    "size": "medium"},
            headers={"Authorization": config.pexels_api_key},
            timeout=30,
        )
        response.raise_for_status()
        videos = response.json().get("videos", [])
    except (requests.RequestException, ValueError) as exc:
        log.warning("Pexels search failed for %r: %s", query, exc)
        return None

    for video in videos:
        files = [f for f in video.get("video_files", []) if f.get("link")]
        # Prefer vertical HD, then anything tall enough to crop without blur.
        files.sort(
            key=lambda f: (
                (f.get("height") or 0) >= (f.get("width") or 0),
                (f.get("width") or 0) >= 720,
                (f.get("height") or 0) >= 1280,
                -(f.get("height") or 0),
            ),
            reverse=True,
        )
        for file in files[:3]:
            if (file.get("height") or 0) < (file.get("width") or 0):
                continue
            if file["link"] in used_urls:
                continue
            target = destination / f"scene_{index:02d}.mp4"
            try:
                with _HTTP.get(file["link"], stream=True, timeout=90) as download:
                    download.raise_for_status()
                    with target.open("wb") as handle:
                        for block in download.iter_content(chunk_size=1 << 16):
                            handle.write(block)
                if target.stat().st_size > 60_000:
                    used_urls.add(file["link"])
                    return target
                target.unlink(missing_ok=True)
            except (requests.RequestException, OSError) as exc:
                log.warning("Pexels download failed: %s", exc)
    return None


# ---------------------------------------------------------------------------
# Pollinations AI scene images (free, no API key) + gradient fallback
# ---------------------------------------------------------------------------
GRADIENT_STOPS = [
    ((7, 11, 19), (18, 30, 48), (39, 52, 78)),
    ((16, 7, 19), (48, 21, 43), (92, 44, 68)),
    ((4, 15, 16), (10, 44, 50), (22, 92, 92)),
    ((24, 11, 5), (70, 35, 14), (130, 72, 28)),
    ((10, 8, 26), (33, 26, 70), (68, 52, 134)),
    ((5, 11, 9), (14, 44, 34), (34, 86, 62)),
]


def fetch_pollinations_image(
    keywords: str,
    destination: Path,
    index: int,
    config: Config = CFG,
    turbo_only: bool = False,
) -> Path | None:
    """Generate a 1080x1920 scene image for $0 via Pollinations.

    The free tier is `model=turbo`; `flux` now typically returns HTTP 402.
    Pollinations rate-limits free IPs to roughly one image every 45 seconds.
    On HTTP 429/402 we take one short backoff before falling through, and on
    any other error we move on immediately so a bad response never stalls the
    whole Short.

    The image is only a *scene plate*; render.py adds Ken Burns motion with
    FFmpeg. Returns None on failure so the next keyless source can be used.
    """
    destination.mkdir(parents=True, exist_ok=True)
    raw = " ".join((keywords or "").split())
    raw = re.sub(r"[\"'`\\]", "", raw)
    raw = re.sub(r"[^A-Za-z0-9 ,.'-]", " ", raw)
    raw = " ".join(raw.split())[:150] or "abstract cinematic vertical scene"
    prompt = (
        f"{raw}, dark moody cinematic digital art, thriller atmosphere, "
        "dramatic shadows, film grain, volumetric light, 9:16 vertical, no text"
    )
    base = (config.pollinations_base_url or "").rstrip("/")
    if not base:
        return None

    models: list[str] = []
    for model in (config.pollinations_model, "turbo"):
        clean = (model or "").strip()
        if clean and clean not in models:
            models.append(clean)
    if not models:
        models = ["turbo"]
    if turbo_only:
        models = ["turbo"]

    seeds = (101 + index, 911 + index * 7, 2029 + index * 13)
    if turbo_only:
        seeds = seeds[:1]

    target = destination / f"scene_{index:02d}.jpg"
    for model in models:
        for attempt, seed in enumerate(seeds):
            url = (
                f"{base}/{quote(prompt, safe='')}"
                f"?width={config.video_width}&height={config.video_height}"
                f"&nologo=true&model={quote(model, safe='')}"
                f"&seed={seed}&enhance=true"
            )
            try:
                with _HTTP.get(url, stream=True, timeout=config.pollinations_timeout) as response:
                    if response.status_code >= 400:
                        body = (response.text or "").strip()[:200]
                        log.warning(
                            "Pollinations %s HTTP %s (model=%s attempt %s): %s",
                            "payment required" if response.status_code == 402 else "error",
                            response.status_code, model, attempt + 1, body,
                        )
                        # Rate-limit / free-tier responses get one short cool-off;
                        # other errors fail fast so rendering never stalls.
                        if response.status_code in (402, 429):
                            time.sleep(_POLLINATIONS_BACKOFF_SECONDS)
                        break  # this model is blocked — move to the next one
                    if not (response.headers.get("content-type") or "").startswith("image/"):
                        log.warning("Pollinations returned non-image response for scene %s", index)
                        continue
                    with target.open("wb") as handle:
                        for block in response.iter_content(chunk_size=1 << 16):
                            handle.write(block)
                if target.exists() and target.stat().st_size > 12_000:
                    log.info(
                        "Pollinations scene %s ready (model=%s attempt %s)",
                        index, model, attempt + 1,
                    )
                    return target
                target.unlink(missing_ok=True)
            except (requests.RequestException, OSError) as exc:
                log.warning(
                    "Pollinations failed for scene %s (model=%s attempt %s): %s",
                    index, model, attempt + 1, exc,
                )
    return None


# ---------------------------------------------------------------------------
# Multi-provider zero-cost scene backdrop generator
#
# Order matters: Hugging Face and Cloudflare each have their own free quota, so
# the cascade spreads a whole story across providers instead of hammering one
# rate-limited endpoint. When every provider is unavailable the caller draws a
# clean layered SVG backdrop — it must never borrow a plate from another scene.
# ---------------------------------------------------------------------------
# Hugging Face Router text-to-image routes, tried in order. The old
# `hf-inference/…/FLUX.1-schnell` route is retired and answers HTTP 410 Gone, so
# the cascade starts on an active SDXL/text-to-image route and falls over to the
# fal-ai and together FLUX routes. Whichever route produces the plate wins; only
# if every route fails does the caller fall through to AI Horde.
_HF_IMAGE_ROUTES: tuple[str, ...] = (
    "https://router.huggingface.co/hf-inference/models/stabilityai/stable-diffusion-xl-base-1.0",
    "https://router.huggingface.co/fal-ai/fal-ai/flux/schnell",
    "https://router.huggingface.co/together/black-forest-labs/FLUX.1-schnell",
)
# Routes that returned 410 in the field. A stale `HF_IMAGE_URL` in .env is
# skipped instead of spending a guaranteed failure on every first scene.
_HF_RETIRED_ROUTES = frozenset(
    {
        "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
    }
)
_CF_FLUX_MODEL = "@cf/black-forest-labs/flux-1-schnell"
_HORDE_SUBMIT = "/generate/async"
_HORDE_CHECK = "/generate/check/{job}"
_HORDE_STATUS = "/generate/status/{job}"
_HORDE_CLIENT = "klipr:1.0:anonymous"
# AI Horde accepts ~2 job submissions per second and answers the rest with
# HTTP 429 ("2 per 1 second"). A 0.7s gap keeps us at ≤1.4/s, so a 9-scene batch
# queues every scene instead of dropping scenes 2/6/9.
_HORDE_SUBMIT_INTERVAL = 0.7
_horde_submit_lock = threading.Lock()
_horde_last_submit_at = 0.0
_MIN_PLATE_BYTES = 12_000
# The scene plate is no longer an empty environment: it is the full story
# illustration. This suffix locks the shared art direction so every frame reads
# as one film instead of unrelated images. Kept short so the whole prompt stays
# under the 220-character cap both Hugging Face and AI Horde accept.
_ILLUSTRATION_STYLE = "3D Pixar storybook art, warm cinematic light, vertical portrait, no text"
_MAX_SCENE_PROMPT = 220


def _clean_backdrop_prompt(prompt: str, limit: int = 560) -> str:
    raw = " ".join((prompt or "").split())
    raw = raw.replace("&", " and ")
    raw = re.sub(r"[\"'`\\]", "", raw)
    raw = re.sub(r"[^A-Za-z0-9 ,.'-]", " ", raw)
    return " ".join(raw.split())[:limit] or (
        "2D storybook illustration, warm golden lighting, expressive characters, "
        "rich detail, vertical 9:16, no text"
    )


def _save_plate_bytes(
    payload: bytes, destination: Path, index: int, content_type: str = ""
) -> Path | None:
    """Persist provider bytes with the matching extension, rejecting tiny stubs."""
    if len(payload) < _MIN_PLATE_BYTES:
        return None
    lowered = (content_type or "").lower()
    suffix = ".png" if "png" in lowered else ".webp" if "webp" in lowered else ".jpg"
    target = destination / f"scene_{index:02d}{suffix}"
    try:
        target.write_bytes(payload)
    except OSError as exc:
        log.warning("Could not write scene backdrop %s (%s)", target.name, exc)
        return None
    return target if target.stat().st_size >= _MIN_PLATE_BYTES else None


# ---------------------------------------------------------------------------
# Gemini native image generation — provider #1
# ---------------------------------------------------------------------------
# Gemini can paint a whole 9:16 story frame with the same GEMINI_API_KEY the
# writer already uses, in a few seconds and with no separate signup. It is the
# first provider in the cascade because it is both the fastest and the only one
# that reliably follows a detailed character sheet.
_GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models"
# Terminal provider failures for one run: a permission error, an exhausted quota
# and a retired model cannot be fixed by retrying scene after scene. The first
# one trips a circuit so the remaining scenes skip Gemini in 0ms and go straight
# to the next provider instead of stalling the render.
_GEMINI_CIRCUIT_CODES = (403, 404, 429)

_gemini_circuit_reason = ""
_gemini_circuit_lock = threading.Lock()
# Gemini image calls are quick, but a burst of ten parallel requests from one
# key is what turns a successful render into a 429 storm. Spacing only the
# submission moment (not the response wait) keeps several requests in flight
# while staying under the per-minute quota, so all ten scenes can use Gemini.
_GEMINI_SUBMIT_INTERVAL = 0.35
_gemini_submit_lock = threading.Lock()
_gemini_last_submit_at = 0.0


def gemini_circuit_open() -> bool:
    """True when Gemini answered 403/404/429 during this run."""
    return bool(_gemini_circuit_reason)


def gemini_circuit_reason() -> str:
    """Why Gemini was short-circuited ("" when healthy)."""
    return _gemini_circuit_reason


def reset_gemini_circuit() -> None:
    """Re-arm Gemini at the start of a new story render."""
    global _gemini_circuit_reason
    with _gemini_circuit_lock:
        _gemini_circuit_reason = ""


def _open_gemini_circuit(index: int, code: int, detail: str) -> None:
    """Trip the per-run Gemini circuit once, with one actionable warning."""
    global _gemini_circuit_reason
    with _gemini_circuit_lock:
        first = not _gemini_circuit_reason
        if first:
            _gemini_circuit_reason = f"HTTP {code} for scene {index}"
    if first:
        hints = {
            403: "GEMINI_API_KEY was rejected (no access to image generation).",
            404: "the configured Gemini image model does not exist for this key.",
            429: "Gemini image quota is exhausted for now.",
        }
        log.warning(
            "Gemini image generation short-circuited for this run: HTTP %s on "
            "scene %s — %s Falling through to Hugging Face / Pollinations / AI "
            "Horde. %s",
            code,
            index,
            hints.get(code, "the provider refused the request."),
            detail,
        )


def _gemini_pace() -> None:
    """Space Gemini submissions so a parallel batch never trips a quota burst."""
    global _gemini_last_submit_at
    with _gemini_submit_lock:
        wait = _gemini_last_submit_at + _GEMINI_SUBMIT_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _gemini_last_submit_at = time.monotonic()


def _gemini_error(response: requests.Response, route: str) -> str:
    """Exact status + provider message, so a silent 400 never hides."""
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("status") or error)
            else:
                detail = str(error or body)
        else:
            detail = str(body)
    except ValueError:
        detail = (response.text or "").strip()
    detail = " ".join(str(detail).split())[:300]
    return f"HTTP {response.status_code} {route} {detail}".strip()


def _gemini_image_from_body(body: Any) -> tuple[bytes, str] | None:
    """Pull the first inline image out of either Gemini response shape."""
    if not isinstance(body, dict):
        return None
    for candidate in body.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData") or part.get("inline_data") or {}
            data = inline.get("data")
            if not data:
                continue
            try:
                return base64.b64decode(data), str(inline.get("mimeType") or "image/png")
            except (ValueError, TypeError):
                return None
    for prediction in body.get("predictions") or []:
        if not isinstance(prediction, dict):
            continue
        data = prediction.get("bytesBase64Encoded") or prediction.get("bytes_base64_encoded")
        if not data:
            continue
        try:
            return base64.b64decode(data), str(prediction.get("mimeType") or "image/png")
        except (ValueError, TypeError):
            return None
    return None


def _gemini_scene_backdrop(
    prompt: str,
    destination: Path,
    index: int,
    config: Config,
    seed: int,
    timeout: int,
) -> Path | None:
    """Gemini native image generation (flash image first, Imagen second)."""
    if _gemini_circuit_reason:
        return None
    token = str(getattr(config, "gemini_api_key", "") or "").strip()
    if not token:
        return None
    aspect = str(getattr(config, "gemini_image_aspect_ratio", "9:16") or "9:16").strip()
    headers = {"x-goog-api-key": token, "Content-Type": "application/json"}
    # Image models need more wall clock than a text call; 20s stops a hung
    # request from eating the whole scene budget while still letting Imagen
    # finish on a slow free tier.
    budget = max(20, int(timeout or 20))
    routes: list[tuple[str, dict[str, Any]]] = [
        (
            str(getattr(config, "gemini_image_model", "") or "gemini-2.5-flash-image"),
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseModalities": ["IMAGE"],
                    "imageConfig": {"aspectRatio": aspect},
                },
            },
        ),
        (
            str(
                getattr(config, "gemini_image_fallback_model", "")
                or "imagen-3.0-generate-002"
            ),
            {
                "instances": [{"prompt": prompt}],
                "parameters": {"sampleCount": 1, "aspectRatio": aspect},
            },
        ),
    ]
    failures: list[str] = []
    for model, payload in routes:
        action = "predict" if "instances" in payload else "generateContent"
        url = f"{_GEMINI_API}/{model}:{action}"
        _gemini_pace()
        try:
            response = _HTTP.post(url, headers=headers, json=payload, timeout=budget)
        except requests.RequestException as exc:
            failures.append(f"{model}: {exc!r}")
            continue
        if response.status_code in _GEMINI_CIRCUIT_CODES:
            # 403/404/429 is terminal for the run — never retry it per scene.
            _open_gemini_circuit(index, response.status_code, _gemini_error(response, model))
            return None
        if response.status_code >= 400:
            failures.append(_gemini_error(response, model))
            log.warning(
                "Gemini route %s failed for scene %s: %s",
                model,
                index,
                failures[-1],
            )
            continue
        try:
            body = response.json()
        except ValueError:
            failures.append(f"{model}: response was not JSON")
            continue
        image = _gemini_image_from_body(body)
        if image is None:
            failures.append(f"{model}: response contained no inline image")
            continue
        data, mime = image
        plate = _save_plate_bytes(data, destination, index, mime)
        if plate is not None:
            log.info("Gemini (%s) painted scene %s", model, index)
            return plate
        failures.append(f"{model}: image failed the plate size gate")
    log.warning(
        "Gemini produced no plate for scene %s: %s", index, "; ".join(failures)[:300]
    )
    return None


# A 403 from HF_TOKEN means the token exists but lacks the Inference Providers
# permission. Retrying it on every scene only repeats the same permission error
# ten times, so the first 403 opens a circuit and the rest of the run skips HF.
# `_storybook_backgrounds` re-arms it at the start of each story render.
_hf_circuit_reason = ""
_hf_circuit_lock = threading.Lock()


def hf_circuit_open() -> bool:
    """True when Hugging Face returned a terminal 403 during this run."""
    return bool(_hf_circuit_reason)


def hf_circuit_reason() -> str:
    """Why Hugging Face was short-circuited ("" when healthy)."""
    return _hf_circuit_reason


def reset_hf_circuit() -> None:
    """Re-arm Hugging Face at the start of a new story render."""
    global _hf_circuit_reason
    with _hf_circuit_lock:
        _hf_circuit_reason = ""


def _open_hf_circuit(index: int, code: int, hint: str, detail: str) -> None:
    """Trip the per-run Hugging Face circuit once, with one actionable warning."""
    global _hf_circuit_reason
    with _hf_circuit_lock:
        first = not _hf_circuit_reason
        if first:
            _hf_circuit_reason = f"HTTP {code} for scene {index}"
    if first:
        log.warning(
            "Hugging Face short-circuited for this run: HTTP %s for scene %s — %s "
            "Skipping Hugging Face and using Cloudflare/AI Horde instead. %s",
            code,
            index,
            hint,
            detail,
        )


def _hf_route_label(url: str) -> str:
    """Short label for a Router endpoint, e.g. ``fal-ai/fal-ai/flux/schnell``."""
    return url.split("router.huggingface.co/", 1)[-1] or url


def _hf_error(response: requests.Response, url: str) -> str:
    """Exact status, route and provider message for the log, never a silent fail."""
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = str(
                body.get("error") or body.get("message") or body.get("detail") or body
            )
        else:
            detail = str(body)
    except ValueError:
        detail = (response.text or "").strip()
    detail = " ".join(str(detail).split())[:300]
    return (
        f"HTTP {response.status_code} {getattr(response, 'reason', '') or ''} "
        f"route={_hf_route_label(url)} {detail}"
    ).strip()


def _hf_image_routes(config: Config) -> list[str]:
    """Configured route first, then every active fallback, minus retired ones."""
    candidates: list[str] = []
    configured = str(getattr(config, "hf_image_url", "") or "").strip()
    if configured:
        candidates.append(configured)
    candidates.extend(_HF_IMAGE_ROUTES)
    routes: list[str] = []
    for route in candidates:
        if not route or route in routes or route in _HF_RETIRED_ROUTES:
            continue
        routes.append(route)
    return routes


def _hf_scene_backdrop(
    prompt: str,
    destination: Path,
    index: int,
    config: Config,
    seed: int,
    timeout: int,
) -> Path | None:
    """Hugging Face Router text-to-image, trying each active route in order.

    Tokens are free but provider routes move: the old hf-inference FLUX route is
    retired (HTTP 410 Gone), so SDXL on hf-inference is tried first, then fal-ai
    and together FLUX. A 403 is terminal for the token, and a 410 on every route
    means the whole HF image family is stale — both trip the per-run circuit so
    the rest of the story falls straight through to AI Horde.
    """
    if _hf_circuit_reason:
        return None
    token = str(getattr(config, "hf_token", "") or "").strip()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "image/png"}
    # 576×1024 is portrait, a multiple of 8 and inside SDXL's trained range.
    # Sending the 1080×1920 video canvas made routed SDXL reject the request.
    payload: dict[str, Any] = {
        "inputs": prompt,
        "parameters": {
            "width": 576,
            "height": 1024,
            "seed": int(seed or 101) + index,
        },
    }

    failures: list[str] = []
    retired = 0
    missing = 0
    tried = 0
    for url in _hf_image_routes(config):
        tried += 1
        try:
            response = _HTTP.post(url, headers=headers, json=payload, timeout=timeout)
            if response.status_code == 403:
                # A permission error can never be fixed by retrying this token.
                _open_hf_circuit(
                    index,
                    403,
                    "HF_TOKEN is missing the 'Inference Providers' permission.",
                    _hf_error(response, url),
                )
                return None
            if response.status_code == 429:
                # The token's free image quota is exhausted; retrying the next
                # scene only repeats the same 429.
                _open_hf_circuit(
                    index,
                    429,
                    "the free Hugging Face image quota is exhausted for now.",
                    _hf_error(response, url),
                )
                return None
            if response.status_code == 404:
                missing += 1
                failures.append(_hf_error(response, url))
                continue
            if response.status_code == 410:
                retired += 1
                failures.append(_hf_error(response, url))
                log.info(
                    "Hugging Face route retired for scene %s: %s",
                    index,
                    _hf_error(response, url),
                )
                continue
            if response.status_code >= 400:
                # Some routed builds reject explicit dimensions; retry the
                # minimal body once before trying the next route.
                log.warning(
                    "Hugging Face route rejected for scene %s (%s) — retrying minimal body",
                    index,
                    _hf_error(response, url),
                )
                response = _HTTP.post(
                    url, headers=headers, json={"inputs": prompt}, timeout=timeout
                )
                if response.status_code == 403:
                    _open_hf_circuit(
                        index,
                        403,
                        "HF_TOKEN is missing the 'Inference Providers' permission.",
                        _hf_error(response, url),
                    )
                    return None
                if response.status_code == 429:
                    _open_hf_circuit(
                        index,
                        429,
                        "the free Hugging Face image quota is exhausted for now.",
                        _hf_error(response, url),
                    )
                    return None
                if response.status_code == 410:
                    retired += 1
                    failures.append(_hf_error(response, url))
                    continue
                if response.status_code == 404:
                    missing += 1
                    failures.append(_hf_error(response, url))
                    continue
        except requests.RequestException as exc:
            failures.append(f"{_hf_route_label(url)}: {exc!r}")
            continue

        if response.status_code >= 400:
            failures.append(_hf_error(response, url))
            log.warning(
                "Hugging Face route failed for scene %s: %s",
                index,
                _hf_error(response, url),
            )
            continue
        content_type = response.headers.get("content-type") or ""
        if not content_type.startswith("image/"):
            failures.append(
                f"{_hf_route_label(url)}: {content_type or 'unknown'} (not an image)"
            )
            continue
        plate = _save_plate_bytes(response.content, destination, index, content_type)
        if plate is not None:
            return plate
        failures.append(f"{_hf_route_label(url)}: image failed the plate size gate")

    detail = "; ".join(failures)[:300]
    if tried and retired == tried:
        # Every route is retired: HF cannot produce an image again this run.
        _open_hf_circuit(
            index,
            410,
            "every Hugging Face image route returned HTTP 410 Gone (deprecated).",
            detail,
        )
    elif tried and missing == tried:
        _open_hf_circuit(
            index,
            404,
            "every configured Hugging Face image route returned HTTP 404 (model gone).",
            detail,
        )
    else:
        log.warning("Hugging Face produced no plate for scene %s: %s", index, detail)
    return None


_cf_circuit_reason = ""
_cf_request_lock = threading.Lock()


def reset_cf_circuit() -> None:
    global _cf_circuit_reason
    with _cf_request_lock:
        _cf_circuit_reason = ""


def _cf_scene_backdrop(
    prompt: str,
    destination: Path,
    index: int,
    config: Config,
    seed: int,
    timeout: int,
) -> Path | None:
    """Cloudflare Workers AI — FLUX.1-schnell (free daily neurons)."""
    global _cf_circuit_reason
    if _cf_circuit_reason:
        return None
    account = str(getattr(config, "cf_account_id", "") or "").strip()
    token = str(getattr(config, "cf_api_token", "") or "").strip()
    if not account or not token:
        return None
    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account}/ai/run/{_CF_FLUX_MODEL}"
    )
    payload = {"prompt": prompt, "steps": 4}
    try:
        # Serialize the short CF requests so a denied key costs one request,
        # including when four scene workers arrive simultaneously.
        with _cf_request_lock:
            if _cf_circuit_reason:
                return None
            response = _HTTP.post(
                url, headers={"Authorization": f"Bearer {token}"}, json=payload, timeout=timeout
            )
            if response.status_code in (401, 403, 404, 429):
                _cf_circuit_reason = f"HTTP {response.status_code}"
    except requests.RequestException as exc:
        log.warning("Cloudflare backdrop failed for scene %s: %s", index, exc)
        return None
    if response.status_code >= 400:
        log.warning(
            "Cloudflare backdrop HTTP %s for scene %s: %s",
            response.status_code,
            index,
            (response.text or "").strip()[:160],
        )
        return None
    content_type = response.headers.get("content-type") or ""
    if content_type.startswith("image/"):
        return _save_plate_bytes(response.content, destination, index, content_type)
    try:
        data = response.json()
    except ValueError:
        log.warning("Cloudflare returned unreadable JSON for scene %s", index)
        return None
    result = data.get("result") if isinstance(data, dict) else None
    encoded = ""
    if isinstance(result, dict):
        encoded = str(result.get("image") or "")
    elif isinstance(result, str):
        encoded = result
    if not encoded:
        log.warning(
            "Cloudflare returned no image for scene %s: %s", index, str(data)[:160]
        )
        return None
    try:
        raw = base64.b64decode(encoded)
    except (ValueError, TypeError) as exc:
        log.warning("Cloudflare base64 decode failed for scene %s: %s", index, exc)
        return None
    return _save_plate_bytes(raw, destination, index, "image/jpeg")


def _horde_config(config: Config) -> tuple[str, str, dict[str, str], list[str]]:
    """Return ``(base_url, api_key, headers, models)`` for AI Horde."""
    base = str(getattr(config, "horde_url", "") or "").rstrip("/")
    key = str(getattr(config, "horde_api_key", "") or "0000000000").strip()
    headers = {
        "apikey": key,
        "Client-Agent": _HORDE_CLIENT,
        "Content-Type": "application/json",
    }
    models = [
        str(model).strip()
        for model in (getattr(config, "horde_models", ()) or ())
        if str(model).strip()
    ]
    return base, key, headers, models


def _horde_payload(
    prompt: str, config: Config, index: int, seed: int
) -> dict[str, Any]:
    """One anonymous SDXL text-to-image job in the scene's portrait aspect."""
    return {
        "prompt": prompt,
        "params": {
            "width": int(getattr(config, "horde_width", 576) or 576),
            "height": int(getattr(config, "horde_height", 1024) or 1024),
            "steps": 28,
            "n": 1,
            "sampler_name": "k_euler_a",
            "cfg_scale": 7.0,
            "karras": True,
            "seed": str(int(seed or 501) + index * 13),
        },
        "nsfw": False,
        "censor_nsfw": True,
        "trusted_workers": False,
        "slow_workers": True,
        "r2": True,
    }


def _horde_post(
    url: str, headers: dict[str, str], payload: dict[str, Any], index: int
) -> requests.Response | None:
    """POST one AI Horde job, returning None only on a transport failure."""
    try:
        return _HTTP.post(url, headers=headers, json=payload, timeout=30)
    except requests.RequestException as exc:
        log.warning("AI Horde submit failed for scene %s: %r", index, exc)
        return None


def _horde_retry_after(response: requests.Response, default: float = 1.2) -> float:
    """Seconds to back off from a 429 ``Retry-After`` header (bounded)."""
    raw = (response.headers.get("retry-after") or "").strip()
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        seconds = default
    return max(0.8, min(seconds, 5.0))


def _horde_submit(prompt: str, config: Config, index: int, seed: int) -> str:
    """Queue one AI Horde job and return its id ("" on any failure)."""
    global _horde_last_submit_at
    base, _key, headers, models = _horde_config(config)
    if not base:
        return ""
    payload = _horde_payload(prompt, config, index, seed)
    if models:
        payload["models"] = models
    url = f"{base}{_HORDE_SUBMIT}"
    # Every submission — the shared batch, a single-scene cascade, parallel
    # stories — passes through one lock that enforces the 0.7s gap, and a burst
    # that still trips "2 per 1 second" gets exactly one retry on 429. A 429 is
    # a rejected request, so the retry can never double-queue a scene.
    with _horde_submit_lock:
        wait = _horde_last_submit_at + _HORDE_SUBMIT_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _horde_last_submit_at = time.monotonic()
        response = _horde_post(url, headers, payload, index)
        if response is not None and response.status_code == 429:
            delay = _horde_retry_after(response)
            log.info(
                "AI Horde submit rate-limited for scene %s — retrying in %.1fs",
                index,
                delay,
            )
            time.sleep(delay)
            _horde_last_submit_at = time.monotonic()
            response = _horde_post(url, headers, payload, index)
    if response is None:
        return ""
    if response.status_code >= 400:
        log.warning(
            "AI Horde submit HTTP %s for scene %s: %s",
            response.status_code,
            index,
            (response.text or "").strip()[:300],
        )
        return ""
    try:
        job = str((response.json() or {}).get("id") or "")
    except ValueError:
        job = ""
    if not job:
        log.warning(
            "AI Horde returned no job id for scene %s: %s",
            index,
            (response.text or "").strip()[:300],
        )
        return ""
    log.info("AI Horde job %s queued for scene %s", job, index)
    return job


def _horde_download(
    job: str, config: Config, index: int, destination: Path
) -> Path | None:
    """Fetch a finished job's image and persist it as the scene plate."""
    base, _key, _headers, _models = _horde_config(config)
    headers = {"apikey": _key, "Client-Agent": _HORDE_CLIENT}
    try:
        status = _HTTP.get(
            f"{base}{_HORDE_STATUS.format(job=job)}", headers=headers, timeout=30
        )
    except requests.RequestException as exc:
        log.warning("AI Horde status failed for scene %s: %r", index, exc)
        return None
    if status.status_code >= 400:
        log.warning(
            "AI Horde status HTTP %s for scene %s: %s",
            status.status_code,
            index,
            (status.text or "").strip()[:300],
        )
        return None
    try:
        data = status.json()
    except ValueError:
        log.warning("AI Horde status unreadable for scene %s", index)
        return None
    generations = data.get("generations") if isinstance(data, dict) else None
    image_url = ""
    if isinstance(generations, list) and generations:
        first = generations[0]
        if isinstance(first, dict):
            image_url = str(first.get("img") or "")
        elif isinstance(first, str):
            image_url = first
    if not image_url:
        log.warning(
            "AI Horde returned no image for scene %s: %s", index, str(data)[:200]
        )
        return None
    try:
        with _HTTP.get(image_url, stream=True, timeout=90) as download:
            if download.status_code >= 400:
                log.warning(
                    "AI Horde image download HTTP %s for scene %s",
                    download.status_code,
                    index,
                )
                return None
            content_type = download.headers.get("content-type") or "image/webp"
            body = download.content
    except requests.RequestException as exc:
        log.warning("AI Horde image download failed for scene %s: %r", index, exc)
        return None
    plate = _save_plate_bytes(body, destination, index, content_type)
    if plate is not None:
        log.info("AI Horde backdrop %s ready (%s)", index, plate.name)
    return plate


def _horde_scene_backdrop(
    prompt: str,
    destination: Path,
    index: int,
    config: Config,
    seed: int,
    timeout: int,
) -> Path | None:
    """AI Horde / Stable Horde — free anonymous render queue (no 402 starvation).

    The public key ``"0000000000"`` needs no signup. A job is submitted
    asynchronously and polled on its own (longer) budget, because an anonymous
    job can sit in the queue while a community worker picks it up. Every failure
    path logs the exact HTTP status and provider message.
    """
    if not getattr(config, "horde_enabled", False):
        return None
    base = str(getattr(config, "horde_url", "") or "").rstrip("/")
    if not base:
        return None
    job = _horde_submit(prompt, config, index, seed)
    if not job:
        return None
    _base, key, _headers, _models = _horde_config(config)
    budget = max(20, int(getattr(config, "horde_timeout", 150) or 150))
    interval = max(1.0, float(getattr(config, "horde_poll_interval", 3.0) or 3.0))
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        try:
            check = _HTTP.get(
                f"{base}{_HORDE_CHECK.format(job=job)}",
                headers={"apikey": key, "Client-Agent": _HORDE_CLIENT},
                timeout=20,
            )
            data = check.json() if check.status_code < 400 else {}
        except (requests.RequestException, ValueError) as exc:
            log.debug("AI Horde check for scene %s failed: %r", index, exc)
            data = {}
        if isinstance(data, dict):
            if data.get("faulted"):
                log.warning(
                    "AI Horde job %s faulted for scene %s: %s",
                    job,
                    index,
                    str(data)[:200],
                )
                return None
            if data.get("done"):
                return _horde_download(job, config, index, destination)
        time.sleep(interval)
    log.warning("AI Horde job %s timed out after %ss for scene %s", job, budget, index)
    return None


def horde_backdrops_batch(
    prompts: dict[int, str],
    destination: Path,
    config: Config = CFG,
    seed: int = 0,
    timeout: int | None = None,
) -> dict[int, Path]:
    """Queue every missing scene on AI Horde at once, then poll them together.

    One anonymous job can wait minutes, so submitting all scenes up front and
    sharing a single poll deadline is far faster than ten sequential jobs.
    Finished scenes are returned immediately; unfinished ones simply fall back
    to the illustrated SVG canvas.
    """
    if not prompts or not getattr(config, "horde_enabled", False):
        return {}
    base, key, headers, _models = _horde_config(config)
    if not base:
        return {}
    jobs: dict[str, int] = {}
    for index, prompt in prompts.items():
        job = _horde_submit(prompt, config, index, seed)
        if job:
            jobs[job] = index
    if len(jobs) < len(prompts):
        log.warning(
            "AI Horde queued %s of %s scenes after paced submissions — the rest "
            "use the SVG canvas",
            len(jobs),
            len(prompts),
        )
    else:
        log.info("AI Horde queued all %s scenes (paced at ≤1.4 submissions/s)", len(jobs))
    if not jobs:
        return {}
    budget = max(30, int(timeout or getattr(config, "horde_batch_timeout", 240) or 240))
    interval = max(1.0, float(getattr(config, "horde_poll_interval", 3.0) or 3.0))
    deadline = time.monotonic() + budget
    pending = dict(jobs)
    plates: dict[int, Path] = {}
    while pending and time.monotonic() < deadline:
        for job, index in list(pending.items()):
            try:
                check = _HTTP.get(
                    f"{base}{_HORDE_CHECK.format(job=job)}",
                    headers={"apikey": key, "Client-Agent": _HORDE_CLIENT},
                    timeout=20,
                )
                data = check.json() if check.status_code < 400 else {}
            except (requests.RequestException, ValueError) as exc:
                log.debug("AI Horde batch check for scene %s failed: %r", index, exc)
                data = {}
            if not isinstance(data, dict):
                continue
            if data.get("faulted"):
                log.warning(
                    "AI Horde job %s faulted for scene %s: %s",
                    job,
                    index,
                    str(data)[:200],
                )
                pending.pop(job, None)
                continue
            if data.get("done"):
                plate = _horde_download(job, config, index, destination)
                pending.pop(job, None)
                if plate is not None:
                    plates[index] = plate
        if pending:
            time.sleep(interval)
    if pending:
        log.info(
            "AI Horde: %s scene(s) still queued after %ss — those use the SVG canvas",
            len(pending),
            budget,
        )
    return plates


def _pollinations_scene_backdrop(
    prompt: str,
    destination: Path,
    index: int,
    config: Config,
    seed: int,
    timeout: int,
) -> Path | None:
    """Pollinations FLUX with retry/backoff (last free provider in the chain)."""
    global _pollinations_cooldown_until
    if time.monotonic() < _pollinations_cooldown_until:
        log.info(
            "Pollinations cooling down after a rate limit — scene %s uses SVG",
            index,
        )
        return None
    base = (getattr(config, "pollinations_base_url", "") or "").rstrip("/")
    if not base:
        return None
    token = str(getattr(config, "pollinations_token", "") or "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if token and "image.pollinations.ai" in base:
        # The legacy free-tier host does not authenticate keys; the Gen host does.
        base = "https://gen.pollinations.ai/image"

    models: list[str] = []
    for model in ("flux", getattr(config, "pollinations_model", ""), "turbo"):
        clean = (model or "").strip()
        if clean and clean not in models:
            models.append(clean)

    target = destination / f"scene_{index:02d}.jpg"
    lock_seed = int(seed or 407) + index * 11
    for model in models:
        for attempt, offset in enumerate((0, 37)):
            url = (
                f"{base}/{quote(prompt, safe='')}"
                f"?width={config.video_width}&height={config.video_height}"
                f"&nologo=true&model={quote(model, safe='')}"
                f"&seed={lock_seed + offset}&enhance=true"
            )
            try:
                with _HTTP.get(
                    url,
                    headers=headers,
                    stream=True,
                    timeout=timeout,
                ) as response:
                    if response.status_code >= 400:
                        if response.status_code in (402, 429):
                            # Free-tier gate: retrying flux/turbo only repeats
                            # the same 402, so cool the provider down once and
                            # let this scene (and the rest) use the SVG plate.
                            _pollinations_cooldown_until = (
                                time.monotonic() + _POLLINATIONS_COOLDOWN_SECONDS
                            )
                            log.warning(
                                "Pollinations backdrop HTTP %s (model=%s) — "
                                "cooling down %.0fs, scene %s uses SVG",
                                response.status_code,
                                model,
                                _POLLINATIONS_COOLDOWN_SECONDS,
                                index,
                            )
                            return None
                        log.warning(
                            "Pollinations backdrop HTTP %s (model=%s attempt %s)",
                            response.status_code,
                            model,
                            attempt + 1,
                        )
                        break  # this model is blocked — move to the next one
                    if not (response.headers.get("content-type") or "").startswith(
                        "image/"
                    ):
                        continue
                    with target.open("wb") as handle:
                        for block in response.iter_content(chunk_size=1 << 16):
                            handle.write(block)
                if target.exists() and target.stat().st_size >= _MIN_PLATE_BYTES:
                    _pollinations_cooldown_until = 0.0
                    log.info(
                        "Pollinations backdrop %s ready (model=%s attempt %s)",
                        index,
                        model,
                        attempt + 1,
                    )
                    return target
                target.unlink(missing_ok=True)
            except (requests.RequestException, OSError) as exc:
                log.warning(
                    "Pollinations backdrop %s failed (model=%s attempt %s): %s",
                    index,
                    model,
                    attempt + 1,
                    exc,
                )
                target.unlink(missing_ok=True)
    return None


def generate_scene_backdrop(
    prompt: str,
    destination: Path,
    index: int,
    config: Config = CFG,
    seed: int = 0,
    timeout: int | None = None,
    providers: tuple[str, ...] | None = None,
) -> Path | None:
    """Generate one full story-illustrated frame through a cascade of zero-cost providers.

    The caller composes the prompt from the story's ``character_sheet`` and the
    scene's ``visual_prompt``; this function appends the shared illustration
    style so every scene reads as one film, and keeps the whole prompt under 220
    characters. Provider order: Cloudflare FLUX.1-schnell (``CF_ACCOUNT_ID`` +
    ``CF_API_TOKEN``), Gemini native images, Hugging Face, Pollinations, then
    explicitly enabled AI Horde. Local craft rendering does not call this path.
    Any provider that is not configured is skipped instantly, and
    a terminal provider failure opens a per-run circuit so it costs one request
    instead of one per scene. ``providers`` lets the batching caller run a subset
    (for example fast providers first, then a single shared AI Horde queue).

    Returns ``None`` when every provider is unavailable or rate-limited. The
    caller then draws a stylized illustrated canvas. This function never returns
    an earlier scene's plate, so a character mismatch can't leak through.
    """
    destination.mkdir(parents=True, exist_ok=True)
    # Keep the whole prompt under 220 characters: both Hugging Face and AI Horde
    # ignore long prompts. The shared art direction is appended once, and the
    # cast/action text is trimmed to whatever room is left so it is never cut
    # out of the prompt entirely.
    style_tail = "" if "storybook" in prompt.lower() else f", {_ILLUSTRATION_STYLE}"
    room = max(80, _MAX_SCENE_PROMPT - len(style_tail))
    base = _clean_backdrop_prompt(prompt, limit=room)
    clean = _clean_backdrop_prompt(f"{base}{style_tail}", limit=_MAX_SCENE_PROMPT)
    budget = max(4, int(timeout or getattr(config, "web_ai_timeout", 9) or 9))
    cascade = (
        ("cloudflare", _cf_scene_backdrop),
        ("gemini", _gemini_scene_backdrop),
        ("huggingface", _hf_scene_backdrop),
        ("pollinations", _pollinations_scene_backdrop),
        ("horde", _horde_scene_backdrop),
    )
    wanted = set(providers) if providers else None
    for name, provider in cascade:
        if wanted is not None and name not in wanted:
            continue
        try:
            path = provider(clean, destination, index, config, seed, budget)
        except Exception as exc:  # provider quirks must never abort a render
            log.warning("%s backdrop failed for scene %s: %s", name, index, exc)
            path = None
        if path is not None:
            log.info("Scene backdrop %s ready via %s", index, name)
            return path
    log.info("No image provider produced scene %s — caller will use SVG", index)
    return None


def fetch_storybook_image(
    prompt: str,
    destination: Path,
    index: int,
    config: Config = CFG,
    seed: int = 0,
    timeout: int | None = None,
    fast_fail: bool = False,
) -> Path | None:
    """Deprecated alias for :func:`generate_scene_backdrop`.

    ``fast_fail`` is accepted for older callers and ignored: the cascade
    already fails over quickly between providers.
    """
    return generate_scene_backdrop(
        prompt, destination, index, config, seed=seed, timeout=timeout
    )


# ---------------------------------------------------------------------------
# Wikimedia Commons (free, no API key) — real high-resolution photography
# ---------------------------------------------------------------------------
WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
_WIKI_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/tiff": ".tiff",
}

# ---------------------------------------------------------------------------
# Query simplification for keyless photo APIs
#
# Stock/AI searches fail when handed whole sentences or camera directions. Both
# Wikimedia and Openverse work best with 1–2 plain English nouns, so verbose
# keywords/image prompts are reduced to their head terms and retried once with
# a broad photographic fallback instead of silently dropping to a gradient.
# ---------------------------------------------------------------------------
_STOPWORDS = frozenset(
    """a an the and or but if of in on at to for with from by as is are was were be
    been being this that these those it its into over under after before around about
    near very just only also than then there here their his her they he she we you your
    our my me i do does did not no yes can could will would should may might must more
    most some any each few own same so such too s t don now""".split()
)

# Action words that make terrible stock-photo queries ("collected turns" returned
# a bag of roses). Content nouns are kept; verbs and participles are dropped.
_VERB_WORDS = frozenset(
    """collected collect collects collecting turn turns turned turning find finds found
    finding discover discovers discovered discovering see sees seen seeing look looks
    looked looking hold holds held holding walk walks walked walking stand stands stood
    standing appear appears appeared appearing reveal reveals revealed revealing show
    shows showed shown showing keep keeps kept keeping leave leaves left leaving take
    takes took taken taking give gives gave given giving make makes made making say says
    said saying tell tells told telling come comes came coming go goes went going get
    gets got gotten getting put puts putting bring brings brought bringing begin begins
    began beginning start starts started starting stop stops stopped stopping move
    moves moved moving run runs ran running sit sits sat sitting lay lays laid lying
    watch watches watched watching stare stares stared staring open opens opened opening
    close closes closed closing use uses used using try tries tried trying""".split()
)

_BROAD_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "tech", "computer", "server", "phone", "internet", "robot", "digital",
            "data", "hack", "network", "software", "algorithm", "camera", "screen",
            "ai", "google", "search",
        ),
        "technology",
    ),
    (
        (
            "police", "crime", "detective", "murder", "case", "investigation",
            "court", "prison", "missing", "evidence", "forensic", "mystery",
        ),
        "mystery",
    ),
    (
        (
            "city", "street", "road", "traffic", "urban", "market", "metro",
            "train", "station", "building", "neon", "night",
        ),
        "city night",
    ),
    (
        (
            "hospital", "doctor", "medical", "patient", "surgery", "clinic",
            "laboratory", "science", "experiment",
        ),
        "hospital",
    ),
    (
        (
            "forest", "jungle", "mountain", "desert", "ocean", "sea", "river",
            "village", "island", "cave", "weather", "storm", "snow",
        ),
        "dark forest",
    ),
    (
        (
            "house", "room", "door", "hallway", "home", "apartment", "hotel",
            "basement", "window", "stairs",
        ),
        "dark room",
    ),
    (
        (
            "money", "business", "office", "bank", "work", "job", "company",
            "factory",
        ),
        "office night",
    ),
    (
        ("person", "man", "woman", "child", "people", "family", "crowd", "face",
         "eyes", "silhouette"),
        "silhouette",
    ),
)
_BROAD_DEFAULT = "cinematic dark"

# Stock providers are full of scanned vintage ephemera (19th-century posters,
# sheet music, engravings). Those look nothing like the dark-cinematic channel,
# so every stock query is nudged toward moody photography and every result whose
# title/URL smells like a scan is skipped.
_STOCK_MOODS = ("cinematic dark", "dramatic lighting")
_VINTAGE_WORDS = ("vintage", "sheet music", "poster", "engraving", "postcard")
_VINTAGE_YEAR = re.compile(r"\b(?:18|19)\d{2}\b")
_POLLINATIONS_BACKOFF_SECONDS = 1.0
# Free-tier Pollinations serves roughly one image per 45 seconds per IP and
# answers HTTP 402 in between. Once that gate is hit, skip the provider for the
# rest of the Short (scenes fall back to SVG in ~0ms) instead of replaying the
# same 402 round-trips scene after scene.
_POLLINATIONS_COOLDOWN_SECONDS = 45.0
_pollinations_cooldown_until = 0.0

# Prepositions/relatives usually start a trailing descriptor ("...with flickering
# lights", "...in the rain"), so the head noun phrase ends there.
_PHRASE_BREAKS = frozenset(
    """with in on at of for from by near inside outside under over after before
    during without within about against between into onto upon and or that which
    who whom whose is are was were be been""".split()
)


def _core_query(keywords: str, limit: int = 2) -> str:
    """Reduce a verbose prompt or keyword string to 1–2 core English nouns."""
    text = re.sub(r"[^\w\s]", " ", str(keywords or "").lower(), flags=re.UNICODE)
    tokens: list[str] = []
    for index, token in enumerate(text.split()):
        if index and token in _PHRASE_BREAKS:
            break
        tokens.append(token)
    tokens = [
        token
        for token in tokens
        if token not in _STOPWORDS
        and token not in _VERB_WORDS
        and not token.isdigit()
    ]
    if not tokens:
        return ""
    # The head noun of an English scene phrase is almost always the last word:
    # "abandoned hospital hallway" → "hospital hallway", "server room" → "server room".
    return " ".join(tokens[-limit:])


def _broad_query(keywords: str) -> str:
    """Pick one broad, photo-friendly fallback term for a failed specific query."""
    text = " ".join(str(keywords or "").lower().split())
    for triggers, query in _BROAD_RULES:
        if any(trigger in text for trigger in triggers):
            return query
    return _BROAD_DEFAULT


def _scene_queries(keywords: str, context: str = "") -> list[str]:
    """Specific 1–2 noun query first, then one broad fallback (deduped)."""
    queries: list[str] = []
    core = _core_query(keywords) or _core_query(context)
    broad = _broad_query(f"{keywords} {context}")
    for candidate in (core, broad):
        if candidate and candidate not in queries:
            queries.append(candidate)
    return queries


def _stock_queries(keywords: str, context: str = "", index: int = 0) -> list[str]:
    """Return dark-cinematic query variants for Wikimedia/Openverse.

    Each base noun query gets a mood suffix so results stay on-brand, then the
    plain queries are kept as a final retry so a strict search can still resolve.
    """
    bases = _scene_queries(keywords, context)
    queries: list[str] = []
    for offset, base in enumerate(bases):
        mood = _STOCK_MOODS[(index + offset) % len(_STOCK_MOODS)]
        candidate = f"{base} {mood}"
        if candidate not in queries:
            queries.append(candidate)
    for base in bases:
        if base not in queries:
            queries.append(base)
    return queries


def _is_vintage(*parts: str) -> bool:
    """True for scanned posters, sheet music, engravings and old postcards."""
    text = " ".join(str(part or "") for part in parts).lower()
    # Ignore thumbnail width prefixes like "1080px-" before looking for years,
    # otherwise a valid modern photo could be mistaken for an 1800s scan.
    text = re.sub(r"\b\d{2,5}px[-_]?", " ", text)
    if any(word in text for word in _VINTAGE_WORDS):
        return True
    return bool(_VINTAGE_YEAR.search(text))


def _save_image(url: str, target: Path) -> str:
    """Download one image URL; return the content type on success, else ""."""
    try:
        with _HTTP.get(url, stream=True, timeout=60) as download:
            download.raise_for_status()
            content_type = (download.headers.get("content-type") or "").lower()
            if not content_type.startswith("image/") or "svg" in content_type:
                return ""
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as handle:
                for block in download.iter_content(chunk_size=1 << 16):
                    handle.write(block)
        if target.exists() and target.stat().st_size > 15_000:
            return content_type
        target.unlink(missing_ok=True)
    except (requests.RequestException, OSError) as exc:
        log.warning("Image download failed: %s", exc)
        target.unlink(missing_ok=True)
    return ""


def fetch_wikimedia_image(
    keywords: str,
    destination: Path,
    index: int,
    config: Config = CFG,
    used_urls: set[str] | None = None,
    context: str = "",
) -> Path | None:
    """Download a free, real photograph from Wikimedia Commons for a scene.

    Tries the 1–2 core English nouns first, then a single broad photographic
    term, so a too-specific query can still return a real high-res plate.
    `used_urls` is shared across the whole video so no photo is downloaded twice.
    """
    if not str(keywords or "").strip():
        return None
    destination.mkdir(parents=True, exist_ok=True)
    used_urls = used_urls if used_urls is not None else set()

    for query in _stock_queries(keywords, context, index):
        try:
            response = _HTTP.get(
                WIKIMEDIA_API,
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": f"{query} filetype:bitmap",
                    "gsrnamespace": 6,
                    "gsrlimit": 12,
                    "prop": "imageinfo",
                    "iiprop": "url|mime|size",
                    "iiurlwidth": config.video_width,
                    "format": "json",
                },
                timeout=30,
            )
            response.raise_for_status()
            pages = (response.json().get("query") or {}).get("pages") or {}
        except (requests.RequestException, ValueError) as exc:
            log.warning("Wikimedia search failed for %r: %s", query, exc)
            continue

        candidates: list[tuple[int, str, str]] = []
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            url = info.get("thumburl") or info.get("url")
            mime = str(info.get("mime") or "").lower()
            if not url or not mime.startswith("image/") or mime == "image/svg+xml":
                continue
            if mime not in _WIKI_EXT:
                continue
            if url in used_urls:
                continue
            title = str(page.get("title") or "")
            if _is_vintage(title, url):
                log.info("Wikimedia skipped vintage file for %r: %s", query, title)
                continue
            width = int(info.get("thumbwidth") or info.get("width") or 0)
            height = int(info.get("thumbheight") or info.get("height") or 0)
            # Prefer large, landscape-at-least images the renderer can crop to 9:16.
            if width < 640 or height < 480:
                continue
            candidates.append((width * height, url, mime))

        candidates.sort(reverse=True)
        for _score, url, mime in candidates[:8]:
            if url in used_urls:
                continue
            target = destination / f"scene_{index:02d}_wiki{_WIKI_EXT[mime]}"
            content_type = _save_image(url, target)
            if content_type:
                used_urls.add(url)
                log.info("Wikimedia scene %s ready via %r (%s)", index, query, mime)
                return target

        log.info("Wikimedia had no usable photo for %r — trying next query", query)

    return None


# ---------------------------------------------------------------------------
# Openverse (free, keyless, no rate-limit wall) — high-resolution photography
# ---------------------------------------------------------------------------
OPENVERSE_API = "https://api.openverse.org/v1/images/"


def fetch_openverse_image(
    keywords: str,
    destination: Path,
    index: int,
    config: Config = CFG,
    used_urls: set[str] | None = None,
    context: str = "",
) -> Path | None:
    """Download a free, high-resolution photo from the keyless Openverse API.

    Openverse aggregates openly-licensed images from Flickr, museums and more.
    Unlike Pollinations there is no per-IP image budget, so it fills scenes 1..N
    while Pollinations is reserved for the hook. Queries are reduced to 1–2 core
    nouns with one broad retry, so verbose prompts still return a real photo.
    `used_urls` is shared across the whole video so no photo is downloaded twice.
    """
    if not str(keywords or "").strip():
        return None
    destination.mkdir(parents=True, exist_ok=True)
    used_urls = used_urls if used_urls is not None else set()

    for query in _stock_queries(keywords, context, index):
        try:
            response = _HTTP.get(
                OPENVERSE_API,
                params={"q": query, "page_size": 12},
                timeout=30,
            )
            response.raise_for_status()
            results = response.json().get("results") or []
        except (requests.RequestException, ValueError) as exc:
            log.warning("Openverse search failed for %r: %s", query, exc)
            continue

        candidates: list[tuple[int, str, str]] = []
        for item in results:
            url = str(item.get("url") or "").strip()
            thumb = str(item.get("thumbnail") or "").strip()
            if not url and not thumb:
                continue
            if (url and url in used_urls) or (thumb and thumb in used_urls):
                continue
            title = str(item.get("title") or "")
            if _is_vintage(title, url, thumb):
                log.info("Openverse skipped vintage file for %r: %s", query, title)
                continue
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            candidates.append((width * height, url, thumb))
        candidates.sort(reverse=True)

        for _score, url, thumb in candidates[:8]:
            for candidate_url in (url, thumb):
                if not candidate_url or candidate_url in used_urls:
                    continue
                target = destination / f"scene_{index:02d}_openverse.jpg"
                content_type = _save_image(candidate_url, target)
                if content_type:
                    used_urls.add(candidate_url)
                    if url:
                        used_urls.add(url)
                    log.info("Openverse scene %s ready via %r (%s)", index, query, content_type)
                    return target

        log.info("Openverse had no usable photo for %r — trying next query", query)

    return None


def make_gradient_card(
    index: int,
    destination: Path,
    width: int = 540,
    height: int = 960,
) -> Path:
    """Create a deterministic multi-stop moody vertical gradient PPM.

    FFmpeg can read PPM natively. render.py scales it to 1080x1920, adds film
    grain and applies zoompan, so this final fallback still feels graded and
    kinetic rather than a flat colour plate.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    stops = GRADIENT_STOPS[index % len(GRADIENT_STOPS)]
    target = destination / f"gradient_{index:02d}.ppm"
    if target.exists():
        return target

    def sample(ratio: float) -> tuple[float, float, float]:
        scaled = min(0.9999, max(0.0, ratio)) * (len(stops) - 1)
        left = int(scaled)
        blend = scaled - left
        a, b = stops[left], stops[min(left + 1, len(stops) - 1)]
        return tuple(a[channel] + (b[channel] - a[channel]) * blend for channel in range(3))

    header = f"P6\n{width} {height}\n255\n".encode("ascii")
    rows = bytearray()
    for y in range(height):
        ratio = y / max(1, height - 1)
        # Gentle vignette + diagonal highlight keeps the gradient alive under zoom.
        vignette = 1.0 - 0.24 * abs(ratio - 0.5) * 2
        base = sample(ratio)
        row = bytearray()
        for x in range(width):
            glow = 0.12 * max(0.0, 1.0 - abs((x / max(1, width - 1)) - 0.42) * 3)
            haze = 0.06 * max(0.0, 1.0 - abs((x / max(1, width - 1)) - 0.80) * 4)
            lift = 1.0 + glow + haze
            for channel in range(3):
                value = int(base[channel] * lift * vignette)
                row.append(max(0, min(255, value)))
        rows.extend(row)
    target.write_bytes(header + bytes(rows))
    return target


def fetch_scene_visual(
    keywords: str,
    destination: Path,
    index: int,
    config: Config = CFG,
    image_prompt: str | None = None,
    used_urls: set[str] | None = None,
) -> Path | None:
    """Pick the best free scene plate while keeping the channel's dark look.

    Every scene first tries the Pollinations `turbo` model so the whole Short
    shares one coherent dark-cinematic art style. Free-tier 429/402 responses
    get a short backoff, then the scene falls back to keyless real photography
    from Wikimedia Commons and Openverse. Stock queries are nudged with
    "cinematic dark"/"dramatic lighting" and scanned vintage ephemera
    (posters, sheet music, engravings) is skipped. Pexels portrait clips are
    used first when configured. `used_urls` is shared by every scene of one
    video so the same photo can never appear twice. Returning None lets
    render.py build a gradient plate.
    """
    used_urls = used_urls if used_urls is not None else set()
    if config.pexels_api_key:
        clip = search_pexels_clips(
            keywords, destination, index, config=config, used_urls=used_urls
        )
        if clip:
            return clip
        log.info("Pexels had no clip for scene %s — using keyless photos", index)

    image = fetch_pollinations_image(
        image_prompt or keywords, destination, index, config, turbo_only=True
    )
    if image:
        return image
    log.info(
        "Pollinations scene %s unavailable — trying Wikimedia/Openverse", index
    )

    context = str(image_prompt or "")
    query = keywords or context
    image = fetch_wikimedia_image(
        query, destination, index, config, used_urls=used_urls, context=context
    )
    if image:
        return image
    return fetch_openverse_image(
        query, destination, index, config, used_urls=used_urls, context=context
    )


# ---------------------------------------------------------------------------
# Google News RSS (free, no API key)
# ---------------------------------------------------------------------------
def fetch_google_news(niche: str, limit: int = 5) -> list[dict[str, Any]]:
    """Return breaking stories for a niche from the public Google News RSS feed."""
    query = " ".join((niche or "technology").split()[:6])
    try:
        response = _HTTP.get(
            "https://news.google.com/rss/search",
            params={"q": f"{query} when:1d", "hl": "en-US", "gl": "US", "ceid": "US:en"},
            timeout=25,
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as exc:
        log.warning("Google News RSS failed for %r: %s", query, exc)
        return []

    stories: list[dict[str, Any]] = []
    for item in root.findall(".//item")[: max(1, limit * 2)]:
        title = html.unescape((item.findtext("title") or "").strip())
        if not title:
            continue
        description = html.unescape(_TAG_RE.sub(" ", item.findtext("description") or ""))
        description = _DEDUPE_RE.sub(" ", description).strip()
        source = html.unescape((item.findtext("source") or "").strip())
        stories.append(
            {
                "title": title,
                "summary": truncate_text(description, 420),
                "url": (item.findtext("link") or "").strip(),
                "published": (item.findtext("pubDate") or "").strip(),
                "source": source,
            }
        )
        if len(stories) >= limit:
            break
    return stories


# ---------------------------------------------------------------------------
# Reddit hot Atom/RSS (free, no OAuth, no key)
# ---------------------------------------------------------------------------
# Reddit's `.json` endpoints now return 403 to anonymous clients. The public
# `.rss` feeds are still served without a key, so the scout reads those with a
# realistic desktop browser User-Agent. RSS carries no vote/comment counts, so
# hot rank is used as the engagement signal.
REDDIT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_REDDIT_NSFW = re.compile(r"\bnsfw\b|\bspoiler\b", re.I)


def _rss_text(value: str) -> str:
    """Strip HTML tags, entities and Reddit boilerplate from an RSS body."""
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[(?:link|comments)\]", " ", text, flags=re.I)
    text = re.sub(r"submitted by\s+/u/\S+", " ", text, flags=re.I)
    return _DEDUPE_RE.sub(" ", text).strip()


def _fetch_reddit_feed(name: str, limit: int) -> ET.Element:
    """Fetch a subreddit Atom feed, retrying rate limits and path variants."""
    headers = {
        "User-Agent": REDDIT_UA,
        "Accept": "application/atom+xml, application/rss+xml, application/xml;q=0.9, */*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    # Canonical feed first, then older-but-still-served path variants.
    urls = [
        f"https://www.reddit.com/r/{name}/.rss",
        f"https://www.reddit.com/r/{name}/hot.rss",
        f"https://www.reddit.com/r/{name}/hot/.rss",
    ]
    last_error: Exception | None = None
    for attempt, url in enumerate(urls):
        for retry in range(2):
            try:
                response = _HTTP.get(
                    url,
                    params={"limit": max(5, min(limit, 25))},
                    headers=headers,
                    timeout=25,
                )
                if response.status_code == 429:
                    # Anonymous Reddit access is rate-limited hard. Honour the
                    # server hint once, then fall through to the next variant.
                    wait = min(6.0, max(1.0, float(response.headers.get("Retry-After") or 2)))
                    log.warning(
                        "Reddit RSS rate-limited r/%s (429) — waiting %.1fs", name, wait
                    )
                    if retry == 0:
                        time.sleep(wait)
                        continue
                    last_error = RuntimeError(f"r/{name} rate-limited (429)")
                    break
                response.raise_for_status()
                content_type = (response.headers.get("content-type") or "").lower()
                if "xml" not in content_type and "atom" not in content_type:
                    raise ValueError(f"unexpected content-type {content_type!r}")
                return ET.fromstring(response.content)
            except (requests.RequestException, ET.ParseError, ValueError) as exc:
                last_error = exc
                # Only 403/404 benefit from trying another RSS path.
                if "403" not in str(exc) and "404" not in str(exc):
                    break
        if attempt == 0 and last_error and "403" not in str(last_error):
            # Rate limit / network errors are unlikely to differ per path.
            break
    if last_error:
        raise last_error
    raise RuntimeError("Reddit RSS returned no usable response")


def _parse_reddit_feed(root: ET.Element, name: str, limit: int) -> list[dict[str, Any]]:
    """Parse a subreddit Atom feed into the scout's post dictionaries."""
    posts: list[dict[str, Any]] = []
    for rank, entry in enumerate(root.findall("atom:entry", NS)):
        categories = " ".join(
            (category.get("term") or "") for category in entry.findall("atom:category", NS)
        )
        if _REDDIT_NSFW.search(categories):
            continue

        title = _rss_text(entry.findtext("atom:title", default="", namespaces=NS))
        if not title or _REDDIT_NSFW.search(title):
            continue

        link = entry.find("atom:link", NS)
        url = (link.get("href") if link is not None else "") or (
            f"https://www.reddit.com/r/{name}"
        )
        raw_id = (entry.findtext("atom:id", default="", namespaces=NS) or "").strip()
        post_id = raw_id.replace("t3_", "") or f"{name}-{rank}"

        posts.append(
            {
                "id": post_id,
                "title": title,
                "summary": _rss_text(
                    entry.findtext("atom:content", default="", namespaces=NS)
                )[:900],
                # RSS exposes no score/comment counts; rank is the free signal.
                "score": 0,
                "comments": 0,
                "hot_rank": rank,
                "rss": True,
                "url": url,
                "subreddit": name,
            }
        )
    return posts[:limit]


def fetch_reddit_hot(subreddit: str, limit: int = 15) -> list[dict[str, Any]]:
    """Return hot discussions from a subreddit's public Atom/RSS feed."""
    name = (subreddit or "").strip().lstrip("r/")
    if not name:
        return []
    try:
        root = _fetch_reddit_feed(name, limit)
    except (requests.RequestException, ET.ParseError, ValueError, RuntimeError) as exc:
        log.warning("Reddit RSS failed for r/%s: %s", name, exc)
        return []
    return _parse_reddit_feed(root, name, limit)


def truncate_text(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: max(0, limit - 1)].rstrip() + "…"


# ---------------------------------------------------------------------------
# VOICE / CAPTIONS
# ---------------------------------------------------------------------------
async def _edge_stream(
    text: str, voice: str, output: Path, rate: str = "+8%", pitch: str = "-4Hz"
) -> list[dict[str, Any]]:
    import edge_tts

    boundaries: list[dict[str, Any]] = []
    # edge-tts 7.x defaults to SentenceBoundary. Ask for word boundaries so the
    # karaoke captions get real per-word timings; older 6.x builds do not take
    # the kwarg, so fall back to the legacy constructor.
    try:
        communicate = edge_tts.Communicate(
            text, voice, rate=rate, pitch=pitch, boundary="WordBoundary"
        )
    except TypeError:  # pragma: no cover - edge-tts < 7 compatibility
        communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    with output.open("wb") as handle:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                handle.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                # edge-tts reports 100-nanosecond ticks.
                boundaries.append(
                    {
                        "word": chunk.get("text", ""),
                        "start": round(chunk.get("offset", 0) / 10_000_000, 3),
                        "end": round(
                            (chunk.get("offset", 0) + chunk.get("duration", 0)) / 10_000_000, 3
                        ),
                    }
                )
    return boundaries


# Distinct character voices for the 2D katha. Each profile is
# (voice, rate, pitch); the scene's `speaker` tag selects one. The four voices
# are deliberately far apart so a listener can tell who is talking without
# looking: bright lively lead, warm mother, deep heavy villain, calm narrator.
_ANIMATED_VOICE_PROFILES: dict[str, tuple[str, str, str]] = {
    "mother": ("hi-IN-SwaraNeural", "-3%", "+1Hz"),
    "hero": ("hi-IN-SwaraNeural", "+2%", "+8Hz"),
    "villain": ("hi-IN-MadhurNeural", "-6%", "-8Hz"),
    "narrator": ("hi-IN-MadhurNeural", "-2%", "+0Hz"),
}
_SPEAKER_VOICE_ALIASES: dict[str, str] = {
    "hero": "hero", "main": "hero", "lead": "hero", "krishna": "hero",
    "kanha": "hero", "protagonist": "hero", "child": "hero",
    "mother": "mother", "maa": "mother", "ma": "mother", "mom": "mother",
    "yashoda": "mother", "female": "mother", "woman": "mother",
    "sister": "mother", "devi": "mother",
    "villain": "villain", "rival": "villain", "enemy": "villain",
    "antagonist": "villain", "trickster": "villain", "king": "villain",
    "narrator": "narrator", "storyteller": "narrator", "sutradhar": "narrator",
    "voiceover": "narrator", "host": "narrator",
}


def _speaker_key(speaker: Any) -> str:
    """Map a scene's speaker tag onto one of the four character voices."""
    raw = str(speaker or "").strip().lower()
    key = _SPEAKER_VOICE_ALIASES.get(raw)
    if key is None:
        key = next(
            (canon for alias, canon in _SPEAKER_VOICE_ALIASES.items() if alias in raw),
            "narrator",
        )
    return key


def _voice_for_speaker(speaker: Any) -> tuple[str, str, str]:
    """Return the (voice, rate, pitch) profile for a scene speaker tag."""
    return _ANIMATED_VOICE_PROFILES[_speaker_key(speaker)]


def synthesize_voice(
    text: str,
    output: Path,
    config: Config = CFG,
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
    expressive: bool = False,
    scenes: list[dict[str, Any]] | None = None,
) -> tuple[Path, list[dict[str, Any]]]:
    """Render a voiceover and return edge-tts word boundaries as a fallback.

    When `expressive` is true (the 2D katha format) the script is spoken
    sentence-by-sentence with a natural pause between sentences. If `scenes`
    carry per-beat `speaker` tags, each beat is voiced with its own character
    voice (mother / hero / villain / narrator) and beats are joined with a tight
    conversational gap. The result is a single WAV whose word boundaries are
    remapped onto the concatenated timeline.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    if expressive and scenes:
        return _synthesize_dialogue_voice(scenes, output, config, voice, rate, pitch)
    if expressive:
        return _synthesize_expressive_voice(text, output, config, voice, rate, pitch)

    boundaries = asyncio.run(
        _edge_stream(
            text,
            voice or config.tts_voice,
            output,
            rate or config.tts_rate,
            pitch or getattr(config, "tts_pitch", "-4Hz"),
        )
    )
    if not output.exists() or output.stat().st_size < 2_000:
        raise RuntimeError("edge-tts produced an empty audio file")
    return output, boundaries


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।॥])\s+")
_DIALOGUE_QUOTES = ('"', "'", "“", "”", "‘", "’", "«", "»")
_ATTRIBUTION_MARKERS = (
    "कहा", "कहती", "कहता", "कहते", "बोला", "बोली", "बोले", "पूछा",
    "पूछती", "पूछता", "जवाब", "उत्तर", "कहते हैं", "कहानी कहती",
)


def _split_spoken_sentences(text: str) -> list[str]:
    """Split a Devanagari script into whole spoken sentences."""
    clean = " ".join(str(text or "").split())
    if not clean:
        return []
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(clean) if part.strip()]
    return parts or [clean]


def _sentence_is_dialogue(sentence: str) -> bool:
    """True for questions, quoted speech and attributed dialogue."""
    text = str(sentence or "").strip()
    if not text:
        return False
    if "?" in text or any(mark in text for mark in _DIALOGUE_QUOTES):
        return True
    return any(marker in text for marker in _ATTRIBUTION_MARKERS)


def _decode_tts_segment(source: Path, destination: Path, config: Config) -> None:
    """Decode an edge-tts MP3 segment into mono 24 kHz PCM WAV."""
    run_command(
        [
            config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source), "-vn", "-ac", "1", "-ar", "24000",
            "-c:a", "pcm_s16le", str(destination),
        ],
        timeout=120,
    )
    if not destination.exists() or destination.stat().st_size < 1_000:
        raise RuntimeError("Could not decode a TTS sentence segment")


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate() or 1
        return handle.getnframes() / float(rate)


def _concat_wav_segments(segments: list[Path], pause_seconds: float, output: Path) -> None:
    """Concatenate PCM WAV segments with a natural pause between them."""
    if not segments:
        raise RuntimeError("No TTS segments to concatenate")
    with wave.open(str(segments[0]), "rb") as first:
        channels = first.getnchannels()
        width = first.getsampwidth()
        rate = first.getframerate()
    silence = b"\x00" * max(0, int(rate * max(0.0, pause_seconds))) * channels * width
    with wave.open(str(output), "wb") as destination:
        destination.setnchannels(channels)
        destination.setsampwidth(width)
        destination.setframerate(rate)
        for index, segment in enumerate(segments):
            with wave.open(str(segment), "rb") as handle:
                destination.writeframes(handle.readframes(handle.getnframes()))
            if index < len(segments) - 1 and silence:
                destination.writeframes(silence)


def _concat_wav_segments_with_gaps(
    segments: list[Path], gaps: list[float], output: Path
) -> None:
    """Concatenate PCM WAV segments with a per-gap silence duration."""
    if not segments:
        raise RuntimeError("No TTS segments to concatenate")
    with wave.open(str(segments[0]), "rb") as first:
        channels = first.getnchannels()
        width = first.getsampwidth()
        rate = first.getframerate()
    frame_bytes = max(1, channels * width)
    with wave.open(str(output), "wb") as destination:
        destination.setnchannels(channels)
        destination.setsampwidth(width)
        destination.setframerate(rate)
        for index, segment in enumerate(segments):
            with wave.open(str(segment), "rb") as handle:
                destination.writeframes(handle.readframes(handle.getnframes()))
            gap = gaps[index] if index < len(gaps) else 0.0
            if gap > 0:
                destination.writeframes(b"\x00" * int(round(rate * gap)) * frame_bytes)


def _synthesize_dialogue_voice(
    scenes: list[dict[str, Any]],
    output: Path,
    config: Config,
    voice: str | None,
    rate: str | None,
    pitch: str | None,
) -> tuple[Path, list[dict[str, Any]]]:
    """Voice every beat with its own character voice and tight pacing.

    Each scene's `speaker` tag selects a locked voice profile, sentences inside
    a beat get a small breath, and separate speakers are joined with a tight
    ~120 ms conversational gap so the katha sounds like real dialogue.
    """
    output = output.with_suffix(".wav")
    beat_pause = max(0, int(getattr(config, "animated_speaker_pause_ms", 120))) / 1000.0
    sentence_pause = max(
        0, int(getattr(config, "animated_sentence_pause_ms", 250))
    ) / 1000.0

    # Flatten the scenes into ordered sentences plus the gap that follows each.
    plan: list[tuple[str, str, float]] = []
    speaker_order: list[str] = []
    for scene in scenes or []:
        text = " ".join(str(scene.get("text") or "").split())
        if not text:
            continue
        speaker_name = _speaker_key(scene.get("speaker"))
        speaker_order.append(speaker_name)
        sentences = _split_spoken_sentences(text) or [text]
        for position, sentence in enumerate(sentences):
            last = position == len(sentences) - 1
            plan.append((sentence, speaker_name, beat_pause if last else sentence_pause))

    if not plan:
        raise RuntimeError("Cannot synthesize an empty voiceover")

    narrator_voice, narrator_rate, narrator_pitch = _ANIMATED_VOICE_PROFILES["narrator"]
    temp_paths: list[Path] = []
    segments: list[Path] = []
    gaps: list[float] = []
    mapped: list[dict[str, Any]] = []
    cursor = 0.0
    try:
        for index, (sentence, speaker, gap) in enumerate(plan):
            voice_name, seg_rate, seg_pitch = _ANIMATED_VOICE_PROFILES[speaker]
            segment_mp3 = output.parent / f"_tts_beat_{index:02d}.mp3"
            segment_wav = output.parent / f"_tts_beat_{index:02d}.wav"
            temp_paths.extend((segment_mp3, segment_wav))
            boundaries = asyncio.run(
                _edge_stream(sentence, voice_name, segment_mp3, seg_rate, seg_pitch)
            )
            _decode_tts_segment(segment_mp3, segment_wav, config)
            duration = _wav_duration(segment_wav)
            for boundary in boundaries:
                mapped.append(
                    {
                        "word": boundary["word"],
                        "start": round(boundary["start"] + cursor, 3),
                        "end": round(boundary["end"] + cursor, 3),
                    }
                )
            segments.append(segment_wav)
            gaps.append(gap)
            cursor += duration + gap
        _concat_wav_segments_with_gaps(segments, gaps, output)
    except Exception as exc:  # pragma: no cover - network/ffmpeg differences
        log.warning(
            "Multi-character dialogue TTS failed (%s) — using a single narrator take",
            exc,
        )
        single_mp3 = output.with_suffix(".mp3")
        temp_paths.append(single_mp3)
        script = " ".join(str(scene.get("text") or "") for scene in scenes)
        mapped = asyncio.run(
            _edge_stream(script, narrator_voice, single_mp3, narrator_rate, narrator_pitch)
        )
        _decode_tts_segment(single_mp3, output, config)
    finally:
        for path in temp_paths:
            try:
                path.unlink()
            except OSError:
                pass

    if not output.exists() or output.stat().st_size < 2_000:
        raise RuntimeError("edge-tts produced an empty voiceover")
    mix = ", ".join(dict.fromkeys(str(s) for s in speaker_order)) or "narrator"
    log.info(
        "Katha dialogue voice: %s beat(s), speakers=%s, %.2fs, %s word boundaries",
        len(plan), mix, cursor, len(mapped),
    )
    return output, mapped


def _synthesize_expressive_voice(
    text: str,
    output: Path,
    config: Config,
    voice: str | None,
    rate: str | None,
    pitch: str | None,
) -> tuple[Path, list[dict[str, Any]]]:
    """Sentence-by-sentence katha delivery with narration/dialogue prosody."""
    output = output.with_suffix(".wav")
    sentences = _split_spoken_sentences(text)
    if not sentences:
        raise RuntimeError("Cannot synthesize an empty voiceover")

    voice_name = voice or config.tts_voice
    narration_rate = rate or getattr(config, "animated_narration_rate", "-10%")
    narration_pitch = pitch or getattr(config, "animated_narration_pitch", "-3Hz")
    dialogue_rate = getattr(config, "animated_dialogue_rate", "-4%")
    dialogue_pitch = getattr(config, "animated_dialogue_pitch", "+2Hz")
    pause = max(0, int(getattr(config, "animated_sentence_pause_ms", 250))) / 1000.0

    temp_paths: list[Path] = []
    segments: list[Path] = []
    mapped: list[dict[str, Any]] = []
    cursor = 0.0
    try:
        for index, sentence in enumerate(sentences):
            dialogue = _sentence_is_dialogue(sentence)
            segment_mp3 = output.parent / f"_tts_seg_{index:02d}.mp3"
            segment_wav = output.parent / f"_tts_seg_{index:02d}.wav"
            temp_paths.extend((segment_mp3, segment_wav))
            boundaries = asyncio.run(
                _edge_stream(
                    sentence,
                    voice_name,
                    segment_mp3,
                    dialogue_rate if dialogue else narration_rate,
                    dialogue_pitch if dialogue else narration_pitch,
                )
            )
            _decode_tts_segment(segment_mp3, segment_wav, config)
            duration = _wav_duration(segment_wav)
            for boundary in boundaries:
                mapped.append(
                    {
                        "word": boundary["word"],
                        "start": round(boundary["start"] + cursor, 3),
                        "end": round(boundary["end"] + cursor, 3),
                    }
                )
            segments.append(segment_wav)
            cursor += duration + (pause if index < len(sentences) - 1 else 0.0)
        _concat_wav_segments(segments, pause, output)
    except Exception as exc:  # pragma: no cover - network/ffmpeg differences
        log.warning(
            "Expressive sentence TTS failed (%s) — using a single warm take", exc
        )
        single_mp3 = output.with_suffix(".mp3")
        temp_paths.append(single_mp3)
        mapped = asyncio.run(
            _edge_stream(text, voice_name, single_mp3, narration_rate, narration_pitch)
        )
        _decode_tts_segment(single_mp3, output, config)
    finally:
        for path in temp_paths:
            try:
                path.unlink()
            except OSError:
                pass

    if not output.exists() or output.stat().st_size < 2_000:
        raise RuntimeError("edge-tts produced an empty voiceover")
    log.info(
        "Expressive katha voice: %s sentence(s), %.2fs, %s word boundaries",
        len(sentences), cursor, len(mapped),
    )
    return output, mapped



# ---------------------------------------------------------------------------
# Word-level timestamps: faster-whisper (local, free)
# ---------------------------------------------------------------------------
def transcribe_words(audio_path: Path, fallback: list[dict[str, Any]] | None = None,
                     config: Config = CFG) -> list[dict[str, Any]]:
    """Transcribe the generated voiceover and return [{word, start, end}]."""
    try:
        from faster_whisper import WhisperModel

        model = WhisperModel(
            config.whisper_model,
            device=config.whisper_device,
            compute_type=config.whisper_compute_type,
        )
        segments, _info = model.transcribe(
            str(audio_path),
            language=config.whisper_language or None,
            word_timestamps=True,
            vad_filter=True,
        )
        words: list[dict[str, Any]] = []
        for segment in segments:
            for word in segment.words or []:
                text = (word.word or "").strip()
                if not text:
                    continue
                words.append(
                    {
                        "word": text,
                        "start": round(float(word.start), 3),
                        "end": round(float(word.end), 3),
                    }
                )
        if words:
            return words
        log.warning("faster-whisper returned no words; using edge-tts boundaries")
    except Exception as exc:
        log.warning("faster-whisper unavailable (%s); using edge-tts boundaries", exc)
    return fallback or []


def probe_media(path: Path, config: Config = CFG) -> dict[str, Any]:
    """Inspect streams + duration with ffprobe. Raises on unreadable media."""
    proc = run_command(
        [
            config.ffprobe_bin, "-v", "error",
            "-show_entries", "format=duration,size:stream=codec_type,width,height",
            "-of", "json",
            str(path),
        ],
        timeout=60,
    )
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return {
        "duration": float(fmt.get("duration") or 0.0),
        "size": int(fmt.get("size") or path.stat().st_size),
        "has_video": video is not None,
        "has_audio": audio is not None,
        "width": int((video or {}).get("width") or 0),
        "height": int((video or {}).get("height") or 0),
    }


def probe_duration(path: Path, config: Config = CFG) -> float:
    try:
        return float(probe_media(path, config)["duration"])
    except Exception:
        return 0.0


def download_binary(url: str, destination: Path, timeout: int = 120) -> Path:
    """Download any remote asset to disk (used for YouTube thumbnails etc.)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with _HTTP.get(url, stream=True, timeout=timeout) as response:
        response.raise_for_status()
        with destination.open("wb") as handle:
            for block in response.iter_content(chunk_size=1 << 16):
                handle.write(block)
    return destination


def bytes_to_mb(num_bytes: int) -> float:
    return round(num_bytes / (1024 * 1024), 2)


def is_mp4_header(data: bytes) -> bool:
    return len(data) > 12 and (b"ftyp" in data[:32] or data[4:8] == b"ftyp")


__all__ = [
    "fetch_channel_feed", "fetch_youtube_metadata", "fetch_ytdlp_info",
    "search_youtube", "fetch_youtube_trending",
    "looks_like_short", "fetch_transcript", "search_pexels_clips",
    "fetch_pollinations_image", "fetch_storybook_image", "generate_scene_backdrop",
    "fetch_wikimedia_image", "fetch_openverse_image",
    "make_gradient_card",
    "fetch_scene_visual", "fetch_google_news", "fetch_reddit_hot", "truncate_text",
    "synthesize_voice", "transcribe_words", "probe_media", "probe_duration",
    "download_binary",
]

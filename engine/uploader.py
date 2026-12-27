"""Minimal YouTube Shorts uploader for the engine autopilot.

Uses Supabase-stored OAuth tokens (same shape as dashboard/src/lib/youtube.ts).
Only runs when auto-publish is explicitly enabled and YouTube is connected.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import requests

from db import Database
from config import CFG, Config

log = logging.getLogger("klipr.uploader")
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
UPLOAD_ENDPOINT = (
    "https://www.googleapis.com/upload/youtube/v3/videos"
    "?uploadType=resumable&part=snippet,status"
)

# Cross-process publish guard: two uploads ~15s apart (Shorts #58/#59) slipped
# through the per-draft publication_claim because nothing serialized or spaced
# uploads globally. The exclusive lockfile works across Render workers/processes
# and the DB cooldown check stops rapid back-to-back uploads even after restart.
try:
    PUBLISH_COOLDOWN_SECONDS = max(
        0.0, float(os.getenv("PUBLISH_COOLDOWN_SECONDS", "90"))
    )
except ValueError:
    PUBLISH_COOLDOWN_SECONDS = 90.0
PUBLISH_LOCK_TIMEOUT_SECONDS = 300.0


@contextlib.contextmanager
def _global_publish_lock(
    db: Database, config: Config = CFG
) -> Iterator[None]:
    """Acquire an exclusive cross-process publish lock and enforce cooldown.

    Yields only when no other process is uploading and no draft was published
    inside PUBLISH_COOLDOWN_SECONDS. Raises RuntimeError on lock/cooldown
    contention so publish_draft can return a clean skip reason.
    """
    lock_dir = config.temp_dir / "publish_locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / "youtube_publish.lock"
    token = uuid.uuid4().hex
    deadline = time.monotonic() + PUBLISH_LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, token.encode("ascii"))
            finally:
                os.close(fd)
            break
        except FileExistsError:
            try:
                age = time.time() - lock_file.stat().st_mtime
            except FileNotFoundError:
                continue
            if age > PUBLISH_LOCK_TIMEOUT_SECONDS:
                log.warning("V2 publish lock stale (%.1fs) — reclaiming", age)
                try:
                    lock_file.unlink()
                except FileNotFoundError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise RuntimeError("global publish lock busy")
            time.sleep(0.25)
    try:
        if PUBLISH_COOLDOWN_SECONDS > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(seconds=PUBLISH_COOLDOWN_SECONDS)
            recent_data = (
                db.client.table("drafts")
                .select("id,published_at")
                .gt("published_at", cutoff.isoformat())
                .order("published_at", desc=True)
                .limit(5)
                .execute()
                .data
            )
            recent = recent_data if isinstance(recent_data, list) else []
            if recent:
                raise RuntimeError(
                    f"publish cooldown active ({PUBLISH_COOLDOWN_SECONDS:.0f}s): "
                    f"draft {recent[0].get('id')} published at {recent[0].get('published_at')}"
                )
        yield
    finally:
        try:
            if lock_file.read_text(encoding="utf-8").strip() == token:
                lock_file.unlink()
        except OSError:
            pass


def _google_error(response: requests.Response) -> str:
    try:
        data = response.json()
        err = data.get("error", {})
        if isinstance(err, dict):
            return err.get("message") or data.get("error_description") or str(err)
        return data.get("error_description") or str(err)
    except Exception:
        return response.text[:300] or f"HTTP {response.status_code}"


def _valid_access_token(db: Database, tokens: dict[str, Any]) -> str:
    from youtube_upload import valid_access_token
    return valid_access_token(db, tokens)


def _video_bytes(db: Database, draft: dict[str, Any]) -> bytes:
    url = str(draft.get("video_url") or "").strip()
    path = str(draft.get("mp4_path") or "").strip()
    if path and Path(path).is_file():
        return Path(path).read_bytes()
    if not url:
        raise RuntimeError("Draft has no rendered video URL/path.")
    # Try storage download for known drafts bucket paths.
    for marker in ("/storage/v1/object/public/drafts/", "/storage/v1/object/sign/drafts/"):
        if marker in url:
            object_path = url.split(marker, 1)[1].split("?", 1)[0]
            data = db.client.storage.from_("drafts").download(object_path)
            if data:
                return data
    response = requests.get(url, timeout=120)
    response.raise_for_status()
    return response.content


from youtube_metadata import (
    MAX_TITLE_CHARS,
    build_youtube_metadata,
    sanitize_backend_tags,
)

_INTERNAL_TAG_PREFIXES = ("v2:metadata=", "v2:")
_INTERNAL_TAGS = {"review_required", "v2", "cinematic_story"}


def public_youtube_tags(tags: list[Any] | None, **context: Any) -> list[str]:
    """Clean, focused hidden keyword tags (5-8, English + Romanized Hindi)."""
    if not tags:
        return []
    return sanitize_backend_tags(tags, **context)


def build_upload_metadata(
    draft: dict[str, Any], *, allow_v2: bool = False, is_v2: bool | None = None
) -> dict[str, Any]:
    """Build the YouTube ``videos.insert`` payload for one Short.

    Titles, descriptions, hashtags and hidden tags are rebuilt through the
    shared sanitizer so legacy drafts also get clean 2026 Shorts SEO.
    V2 realistic/cinematic AI Shorts declare ``containsSyntheticMedia: true``
    in ``status`` as required by YouTube's synthetic-media disclosure policy.
    """
    from api_server import _is_v2_draft

    v2 = bool(is_v2 if is_v2 is not None else (allow_v2 or _is_v2_draft(draft)))
    # Defense for legacy stored drafts: never let spaced hashtag strings such
    # as "#assam birds" or "#ghatna anokhi" reach the upload payload.
    safe_draft = dict(draft)
    if isinstance(draft.get("tags"), list):
        safe_draft["tags"] = [
            tag for tag in draft["tags"]
            if not (str(tag or "").lstrip().startswith("#") and any(c.isspace() for c in str(tag)))
        ]
    clean = build_youtube_metadata(safe_draft)
    status: dict[str, Any] = {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False,
    }
    if v2:
        status["containsSyntheticMedia"] = True
    return {
        "snippet": {
            "title": clean["title"][:MAX_TITLE_CHARS],
            "description": clean["description"][:5000],
            "tags": clean["tags"],
            "categoryId": "22",
        },
        "status": status,
    }


def publish_draft(db: Database, draft: dict[str, Any], *, allow_v2: bool = False) -> dict[str, Any]:
    from api_server import _is_v2_draft, _is_review_only
    if not allow_v2 and (_is_v2_draft(draft) or _is_review_only(draft)):
        return {"published": False, "reason": "V2 visual review required"}
    settings = db.get_settings()
    # V2 auto-publish is decoupled from legacy auto_publish, but still requires
    # explicit v2_auto_publish + autopilot mode. Legacy non-V2 publish remains
    # frozen unless auto_publish is enabled.
    legacy_auto_publish = settings.get("auto_publish", CFG.autopilot_auto_publish) is True
    v2_auto_publish = allow_v2 and settings.get("v2_auto_publish") is True
    if settings.get("mode") != "autopilot" or not (v2_auto_publish or ((not allow_v2) and legacy_auto_publish)):
        return {"published": False, "reason": "auto_publish disabled"}
    if not settings.get("youtube_connected"):
        return {"published": False, "reason": "youtube not connected"}
    if draft.get("youtube_video_id") or draft.get("status") == "posted":
        return {"published": False, "reason": "already published"}
    if draft.get("status") == "rejected":
        return {"published": False, "reason": "QA rejected"}
    try:
        with _global_publish_lock(db, CFG):
            return _publish_draft_locked(db, draft, settings, allow_v2=allow_v2)
    except RuntimeError as exc:
        message = str(exc)
        if "publish" in message and ("cooldown" in message or "lock" in message):
            log.warning("V2 publish guard blocked draft %s: %s", draft.get("id"), message)
            return {"published": False, "reason": message}
        raise


def _publish_draft_locked(
    db: Database,
    draft: dict[str, Any],
    settings: dict[str, Any],
    *,
    allow_v2: bool = False,
) -> dict[str, Any]:
    tokens = settings.get("youtube_tokens") or {}
    if not isinstance(tokens, dict):
        tokens = {}
    access_token = _valid_access_token(db, tokens)
    video = _video_bytes(db, draft)
    if len(video) < 10_000:
        raise RuntimeError("Video file is empty or truncated.")
    claim = uuid.uuid4().hex
    statuses = ["scheduled", "approved", "waiting_ok"] + (["review"] if allow_v2 else [])
    claimed = db.client.table("drafts").update({"publication_claim": claim}).eq(
        "id", draft["id"]).is_("publication_claim", "null").is_("youtube_video_id", "null").in_("status", statuses).execute().data
    if not claimed:
        return {"published": False, "reason": "publication already claimed"}
    metadata = build_upload_metadata(draft, allow_v2=allow_v2)
    session = requests.post(UPLOAD_ENDPOINT, headers={
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(len(video)),
    }, json=metadata, timeout=60)
    if not session.ok:
        db.update_draft(draft["id"], {"publication_claim": None})
        raise RuntimeError(f"YouTube upload init failed: {_google_error(session)}")
    upload_url = session.headers.get("location")
    if not upload_url:
        raise RuntimeError("YouTube did not return a resumable upload URL.")
    uploaded = requests.put(upload_url, headers={
        "Content-Type": "video/mp4",
        "Content-Length": str(len(video)),
    }, data=video, timeout=300)
    if not uploaded.ok:
        raise RuntimeError(f"YouTube upload failed: {_google_error(uploaded)}")
    result = uploaded.json()
    video_id = str(result.get("id") or "")
    if not video_id:
        raise RuntimeError("YouTube accepted upload but returned no video id.")
    db.client.table("drafts").update({
        "status": "posted",
        "youtube_video_id": video_id,
        "published_at": datetime.now(timezone.utc).isoformat(),
        "title": metadata["snippet"]["title"],
        "description": metadata["snippet"]["description"],
        "tags": metadata["snippet"]["tags"],
    }).eq("id", draft["id"]).eq("publication_claim", claim).execute()
    watch = f"https://www.youtube.com/watch?v={video_id}"
    log.info("Published draft %s -> %s", draft.get("id"), watch)
    return {"published": True, "video_id": video_id, "watch_url": watch}

"""Minimal YouTube Shorts uploader for the engine autopilot.

Uses Supabase-stored OAuth tokens (same shape as dashboard/src/lib/youtube.ts).
Only runs when auto-publish is explicitly enabled and YouTube is connected.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from db import Database
from config import CFG

log = logging.getLogger("klipr.uploader")
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
UPLOAD_ENDPOINT = (
    "https://www.googleapis.com/upload/youtube/v3/videos"
    "?uploadType=resumable&part=snippet,status"
)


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


_INTERNAL_TAG_PREFIXES = ("v2:metadata=", "v2:")
_INTERNAL_TAGS = {"review_required", "v2", "cinematic_story"}


def public_youtube_tags(tags: list[Any] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        tag = str(raw).strip().lstrip("#")
        low = tag.lower()
        if not tag or low in _INTERNAL_TAGS or any(low.startswith(p) for p in _INTERNAL_TAG_PREFIXES):
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(tag)
    return out[:12]


def build_upload_metadata(
    draft: dict[str, Any], *, allow_v2: bool = False, is_v2: bool | None = None
) -> dict[str, Any]:
    """Build the YouTube ``videos.insert`` payload for one Short.

    V2 realistic/cinematic AI Shorts declare ``containsSyntheticMedia: true``
    in ``status`` as required by YouTube's synthetic-media disclosure policy.
    """
    from api_server import _is_v2_draft

    v2 = bool(is_v2 if is_v2 is not None else (allow_v2 or _is_v2_draft(draft)))
    description = str(draft.get("description") or "").strip()
    if "#shorts" not in description.lower():
        description = (description + "\n\n#Shorts").strip()
    status: dict[str, Any] = {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False,
    }
    if v2:
        status["containsSyntheticMedia"] = True
    return {
        "snippet": {
            "title": str(draft.get("title") or "Klipr Short")[:100],
            "description": description[:5000],
            "tags": public_youtube_tags(draft.get("tags") or []),
            "categoryId": "22",
        },
        "status": status,
    }


def publish_draft(db: Database, draft: dict[str, Any], *, allow_v2: bool = False) -> dict[str, Any]:
    from api_server import _is_v2_draft, _is_review_only
    if not allow_v2 and (_is_v2_draft(draft) or _is_review_only(draft)):
        return {"published": False, "reason": "V2 visual review required"}
    settings = db.get_settings()
    # auto_publish can be controlled by DB setting or env.
    auto_publish = settings.get("auto_publish", CFG.autopilot_auto_publish) is True
    if not auto_publish or settings.get("mode") != "autopilot":
        return {"published": False, "reason": "auto_publish disabled"}
    if not settings.get("youtube_connected"):
        return {"published": False, "reason": "youtube not connected"}
    if draft.get("youtube_video_id") or draft.get("status") == "posted":
        return {"published": False, "reason": "already published"}
    if draft.get("status") == "rejected":
        return {"published": False, "reason": "QA rejected"}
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
    }).eq("id", draft["id"]).eq("publication_claim", claim).execute()
    watch = f"https://www.youtube.com/watch?v={video_id}"
    log.info("Published draft %s -> %s", draft.get("id"), watch)
    return {"published": True, "video_id": video_id, "watch_url": watch}

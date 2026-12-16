"""Minimal YouTube Shorts uploader for the engine autopilot.

Uses Supabase-stored OAuth tokens (same shape as dashboard/src/lib/youtube.ts).
Only runs when auto-publish is explicitly enabled and YouTube is connected.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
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
    access = str(tokens.get("access_token") or "")
    expires_at = int(tokens.get("expires_at") or 0)
    if access and expires_at - 90_000 > int(time.time() * 1000):
        return access
    refresh = str(tokens.get("refresh_token") or "")
    if not refresh:
        raise RuntimeError("YouTube token expired and no refresh token is stored.")
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise RuntimeError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not configured.")
    response = requests.post(TOKEN_ENDPOINT, data={
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }, timeout=30)
    if not response.ok:
        raise RuntimeError(f"Google token refresh failed: {_google_error(response)}")
    refreshed = response.json()
    merged = {**tokens, **refreshed, "expires_at": int(time.time() * 1000) + int(refreshed.get("expires_in", 0)) * 1000}
    db.client.table("settings").update({"youtube_tokens": merged}).eq("id", 1).execute()
    return str(refreshed["access_token"])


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


def publish_draft(db: Database, draft: dict[str, Any]) -> dict[str, Any]:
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
    claimed = db.client.table("drafts").update({"publication_claim": claim}).eq(
        "id", draft["id"]).is_("publication_claim", "null").is_("youtube_video_id", "null").neq("status", "rejected").execute().data
    if not claimed:
        return {"published": False, "reason": "publication already claimed"}
    description = str(draft.get("description") or "").strip()
    if "#shorts" not in description.lower():
        description = (description + "\n\n#Shorts").strip()
    tags = [str(t).strip().lstrip("#") for t in (draft.get("tags") or []) if str(t).strip()][:12]
    metadata = {
        "snippet": {
            "title": str(draft.get("title") or "Klipr Short")[:100],
            "description": description[:5000],
            "tags": tags,
            "categoryId": "22",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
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
    }).eq("id", draft["id"]).execute()
    watch = f"https://www.youtube.com/watch?v={video_id}"
    log.info("Published draft %s -> %s", draft.get("id"), watch)
    return {"published": True, "video_id": video_id, "watch_url": watch}

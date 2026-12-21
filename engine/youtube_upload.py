"""OAuth resolution and live YouTube stats sync. Never log credential payloads."""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

TOKEN_URI = "https://oauth2.googleapis.com/token"
VIDEOS_API = "https://www.googleapis.com/youtube/v3/videos"


def resolve_credentials(settings, directory=None):
    directory = Path(directory or Path(__file__).parent)
    stored = settings.get("youtube_oauth_json") or {}
    if isinstance(stored, str):
        stored = json.loads(stored)
    legacy = settings.get("youtube_tokens") or {}
    local = {}
    for name in ("client_secret.json", "token.json", "youtube_token.json"):
        path = directory / name
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            local.update(data.get("installed") or data.get("web") or data)
    result = {}
    for key, env in (("client_id", "GOOGLE_CLIENT_ID"),
                     ("client_secret", "GOOGLE_CLIENT_SECRET"),
                     ("refresh_token", "YOUTUBE_REFRESH_TOKEN")):
        result[key] = os.getenv(env) or local.get(key) or stored.get(key)
    result["refresh_token"] = result["refresh_token"] or legacy.get("refresh_token")
    result["token_uri"] = TOKEN_URI
    if not all(result.get(key) for key in ("client_id", "client_secret", "refresh_token")):
        raise RuntimeError("YouTube OAuth client credentials or refresh token are missing.")
    return result


def valid_access_token(db, tokens):
    settings = db.get_settings()
    credentials = resolve_credentials(settings)
    if tokens.get("access_token") and int(tokens.get("expires_at") or 0) > int(time.time()*1000) + 90000:
        return tokens["access_token"]
    response = requests.post(TOKEN_URI, data={
        **{key: credentials[key] for key in ("client_id", "client_secret", "refresh_token")},
        "grant_type": "refresh_token",
    }, timeout=30)
    if not response.ok:
        raise RuntimeError(f"Google OAuth refresh failed (HTTP {response.status_code}).")
    fresh = response.json()
    if not fresh.get("access_token"):
        raise RuntimeError("Google OAuth response omitted access token.")
    merged = {**tokens, "refresh_token": credentials["refresh_token"], **fresh,
              "expires_at": int(time.time()*1000) + int(fresh.get("expires_in", 3600))*1000}
    credentials.update({key: merged[key] for key in ("access_token", "refresh_token", "expires_at")})
    db.client.table("settings").update({"youtube_tokens": merged,
        "youtube_oauth_json": credentials}).eq("id", 1).execute()
    return merged["access_token"]



def _oauth_tokens(settings: dict[str, Any]) -> dict[str, Any]:
    stored = settings.get("youtube_oauth_json") or {}
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except Exception:
            stored = {}
    tokens = dict(stored if isinstance(stored, dict) else {})
    legacy = settings.get("youtube_tokens") or {}
    if isinstance(legacy, dict):
        for key in ("access_token", "expires_at", "refresh_token"):
            if not tokens.get(key) and legacy.get(key):
                tokens[key] = legacy[key]
    return tokens


def sync_youtube_stats(db, *, force: bool = False, max_age_seconds: int = 900) -> dict[str, Any]:
    """Refresh public stats for published drafts using OAuth (no API key)."""
    settings = db.get_settings()
    rows = (db.client.table("drafts")
        .select("id,youtube_video_id,stats_synced_at")
        .neq("youtube_video_id", "null")
        .execute().data or [])
    rows = [r for r in rows if str(r.get("youtube_video_id") or "").strip()]
    if not rows:
        return {"synced": 0, "skipped": 0, "reason": "no published drafts"}
    now = time.time()
    fresh = []
    skipped = 0
    for row in rows:
        ts = row.get("stats_synced_at")
        if not force and ts:
            try:
                age = now - datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
                if age < max_age_seconds:
                    skipped += 1
                    continue
            except Exception:
                pass
        fresh.append(row)
    if not fresh:
        return {"synced": 0, "skipped": skipped, "reason": "fresh"}
    tokens = _oauth_tokens(settings)
    access_token = valid_access_token(db, tokens)
    by_id = {str(r["youtube_video_id"]): r for r in fresh}
    synced = 0
    errors: list[str] = []
    ids = list(by_id.keys())
    for start in range(0, len(ids), 50):
        batch = ids[start:start + 50]
        response = requests.get(VIDEOS_API, params={
            "part": "statistics,status", "id": ",".join(batch),
        }, headers={"Authorization": f"Bearer {access_token}"}, timeout=30)
        if not response.ok:
            errors.append(f"statistics HTTP {response.status_code}")
            continue
        for item in response.json().get("items") or []:
            vid = str(item.get("id") or "")
            row = by_id.get(vid)
            if not row:
                continue
            stats = item.get("statistics") or {}
            status = item.get("status") or {}
            privacy = str(status.get("privacyStatus") or "") or None
            patch = {
                "views": int(stats.get("viewCount") or 0),
                "likes": int(stats.get("likeCount") or 0),
                "comments": int(stats.get("commentCount") or 0),
                "stats_synced_at": datetime.now(timezone.utc).isoformat(),
            }
            if privacy:
                patch["youtube_privacy_status"] = privacy
            db.client.table("drafts").update(patch).eq("id", row["id"]).execute()
            synced += 1
    return {"synced": synced, "skipped": skipped, "errors": errors[:5]}

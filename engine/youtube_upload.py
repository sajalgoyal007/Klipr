"""OAuth resolution for local and cloud uploads. Never log credential payloads."""
import json
import os
import time
from pathlib import Path

import requests

TOKEN_URI = "https://oauth2.googleapis.com/token"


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

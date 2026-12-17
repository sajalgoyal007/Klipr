import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from youtube_upload import resolve_credentials, valid_access_token, TOKEN_URI
from api_server import public_payload
from uploader import publish_draft, _video_bytes


class OAuthTests(unittest.TestCase):
    def test_precedence_and_legacy_refresh(self):
        settings = {"youtube_oauth_json": {"client_id": "stored", "client_secret": "stored-secret"},
                    "youtube_tokens": {"refresh_token": "legacy-refresh"}}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "GOOGLE_CLIENT_ID": "local", "GOOGLE_CLIENT_SECRET": "", "YOUTUBE_REFRESH_TOKEN": ""}):
            result = resolve_credentials(settings, directory)
        self.assertEqual(result["client_id"], "local")
        self.assertEqual(result["refresh_token"], "legacy-refresh")
        self.assertEqual(result["token_uri"], TOKEN_URI)

    def test_refresh_preserves_legacy_and_persists_both(self):
        db = Mock()
        credentials = {"client_id": "id", "client_secret": "secret", "refresh_token": "refresh"}
        response = Mock(ok=True)
        response.json.return_value = {"access_token": "new", "expires_in": 3600}
        with patch("youtube_upload.resolve_credentials", return_value=credentials), patch("youtube_upload.requests.post", return_value=response):
            self.assertEqual(valid_access_token(db, {"channel_id": "channel"}), "new")
        saved = db.client.table.return_value.update.call_args.args[0]
        self.assertEqual(saved["youtube_tokens"]["channel_id"], "channel")
        self.assertEqual(saved["youtube_tokens"]["refresh_token"], "refresh")
        self.assertEqual(saved["youtube_oauth_json"]["access_token"], "new")

    def test_http_redacts_nested_secrets(self):
        self.assertEqual(public_payload({"settings": {"youtube_connected": True,
            "youtube_tokens": {"refresh_token": "secret"}, "youtube_oauth_json": {"client_secret": "secret"}}}),
            {"settings": {"youtube_connected": True}})

    def test_remote_video_fallback(self):
        response = Mock(content=b"video")
        with patch("uploader.requests.get", return_value=response) as get:
            self.assertEqual(_video_bytes(Mock(), {"mp4_path": "missing-video.mp4", "video_url": "https://example.test/video.mp4"}), b"video")
        get.assert_called_once()

    def test_existing_youtube_id_never_uploads(self):
        db = Mock()
        db.get_settings.return_value = {"mode": "autopilot", "auto_publish": True, "youtube_connected": True}
        with patch("uploader._valid_access_token") as token:
            self.assertFalse(publish_draft(db, {"id": 30, "status": "scheduled", "youtube_video_id": "existing"})["published"])
        token.assert_not_called()

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api_server import StudioService, run_autopilot_cycle
from config import CFG, Config
from db import Database
from studio_jobs import StudioJobs
from uploader import publish_draft


class AutonomousStudioTests(unittest.TestCase):
    def test_defaults_and_daily_capacity(self):
        with patch.dict(os.environ, {"AUTOPILOT_MIN_SCORE":"60", "AUTOPILOT_INTERVAL_HOURS":"2.5", "DAILY_VIDEO_LIMIT":"8", "AUTOPILOT_AUTO_PUBLISH":"true"}):
            cfg = Config()
        self.assertEqual((cfg.autopilot_min_score, cfg.autopilot_interval_hours, cfg.daily_video_limit), (60, 2.5, 8))
        db = Database.__new__(Database); db.cfg = replace(CFG, daily_video_limit=8)
        db.get_settings = Mock(return_value={"daily_limit":7})
        # Free-tier safety cap: DB/config may request more, but daily cap never exceeds 3.
        self.assertEqual(db.daily_limit(), 3)
        db.get_settings = Mock(return_value={"daily_limit":2})
        self.assertEqual(db.daily_limit(), 2)

    def test_queue_runs_before_scout(self):
        service = Mock()
        service.produce.return_value = {"status":"ok"}
        lock = threading.Lock()
        run_autopilot_cycle(service, lock, 60)
        service.scout.assert_not_called()
        self.assertFalse(lock.locked())

    def test_empty_queue_scouts_and_retries_once(self):
        service = Mock()
        service.produce.side_effect = [{"status":"idle"}, {"status":"ok"}]
        service.scout.return_value = {"count":3}
        result = run_autopilot_cycle(service, threading.Lock(), 60)
        self.assertEqual(service.produce.call_count, 2)
        self.assertEqual(result["scout"]["count"], 3)

    def test_quota_stops_before_producer_imported_work(self):
        db = Mock(); db.count_drafts_today.return_value=8; db.daily_limit.return_value=8
        db.get_settings.return_value={"v2_auto_publish":True}
        with patch("db.Database", return_value=db), patch("producer.Producer") as producer:
            self.assertEqual(StudioService().produce()["status"], "quota_reached")
        producer.assert_not_called()

    def test_publish_false_overrides_true_environment(self):
        db = Mock(); db.get_settings.return_value={"auto_publish":False,"mode":"autopilot","youtube_connected":True}
        with patch.dict(os.environ, {"AUTOPILOT_AUTO_PUBLISH":"true"}), patch("uploader.requests.post") as post:
            result = publish_draft(db, {"id":1,"status":"scheduled"})
        self.assertFalse(result["published"])
        post.assert_not_called()

    def test_posted_and_rejected_never_reupload(self):
        db = Mock(); db.get_settings.return_value={"auto_publish":True,"mode":"autopilot","youtube_connected":True}
        with patch("uploader.requests.post") as post:
            for status in ("posted","rejected"):
                self.assertFalse(publish_draft(db, {"id":1,"status":status})["published"])
        post.assert_not_called()

    def test_storage_creates_public_bucket_and_preserves_url(self):
        db = Database.__new__(Database); db.client=Mock()
        db.client.storage.list_buckets.return_value=[]
        bucket=db.client.storage.from_.return_value
        bucket.get_public_url.return_value="https://example.test/storage/v1/object/public/klipr-renders/clip.mp4"
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"clip.mp4"; path.write_bytes(b"test video")
            url=db.upload_video(path,"clip.mp4")
        self.assertIn("/klipr-renders/",url)
        db.client.storage.create_bucket.assert_called_once()
        self.assertTrue(db.client.storage.create_bucket.call_args.kwargs["options"]["public"])
        bucket.upload.assert_called_once()

    def test_watchdog_kills_owner_before_unlocking(self):
        lock=threading.Lock(); lock.acquire()
        jobs=StudioJobs(lock)
        process=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=os.name!="nt")
        try:
            with patch("studio_jobs.JOB_TIMEOUT_SECONDS",0.1), patch("db.Database") as database:
                jobs._watch(process,"test-owner")
            self.assertIsNotNone(process.poll())
            self.assertFalse(lock.locked())
            snapshot = jobs.snapshot()
            self.assertEqual(snapshot["stage"],"timed_out")
            self.assertTrue(any("watchdog" in line for line in snapshot["log"]))
            database.return_value.recover_job.assert_called_once_with("test-owner")
        finally:
            if process.poll() is None: process.kill(); process.wait()

    def test_busy_job_does_not_start_second_process(self):
        lock=threading.Lock();lock.acquire()
        jobs=StudioJobs(lock)
        with patch("studio_jobs.subprocess.Popen") as popen:
            self.assertEqual(jobs.start("produce")["status"],"busy")
        popen.assert_not_called()
        lock.release()


if __name__ == "__main__": unittest.main()

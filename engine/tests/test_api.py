from __future__ import annotations
import http.client
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import requests
from api_server import StudioServer, StudioService


class FakeService:
    def scout(self):
        return {"status":"ok","ideas":[{"id":17,"title":"नई कहानी"}],"count":1}
    def produce(self,idea_id=None):
        return {"status":"ok","idea_id":idea_id or 17,"draft_status":"waiting_ok","mp4_path":"C:/clips/story.mp4"}


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=StudioServer(("127.0.0.1",0),FakeService())
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f"http://127.0.0.1:{cls.server.server_port}"
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def test_http_scout_produce_and_health(self):
        self.assertEqual(requests.get(self.url+"/health",timeout=5).status_code,200)
        result=requests.post(self.url+"/scout",json={},timeout=5).json()
        self.assertEqual(result["ideas"][0]["title"],"नई कहानी")
        result=requests.post(self.url+"/produce",json={"idea_id":21},timeout=5).json()
        self.assertEqual((result["idea_id"],result["draft_status"]),(21,"waiting_ok"))
    def test_publish_requires_secret_and_valid_draft(self):
        with patch.dict(os.environ, {"KLIPR_API_SECRET": "test-secret"}), patch.object(self.server.jobs, "start", return_value={"status":"accepted"}) as start:
            self.assertEqual(requests.post(self.url+"/publish",json={"draft_id":30},timeout=5).status_code,401)
            headers={"Authorization":"Bearer test-secret"}
            self.assertEqual(requests.post(self.url+"/publish",json={"draft_id":True},headers=headers,timeout=5).status_code,400)
            start.assert_not_called()
            self.assertEqual(requests.post(self.url+"/publish",json={"draft_id":30},headers=headers,timeout=5).status_code,202)
            start.assert_called_once_with("publish",30)
    def test_autopilot_secret_optional_and_health_public(self):
        with patch.dict(os.environ, {"AUTOPILOT_SECRET": "cron-test-token"}), \
             patch.object(self.server.jobs, "start", return_value={"status": "accepted"}) as start:
            self.assertEqual(requests.get(self.url+"/health",timeout=5).status_code,200)
            self.assertEqual(requests.post(self.url+"/autopilot",json={},timeout=5).status_code,401)
            self.assertEqual(requests.post(self.url+"/autopilot",json={},headers={"Authorization":"Bearer cron-test-token"},timeout=5).status_code,202)
            start.assert_called_once_with("autopilot",None)
        with patch.dict(os.environ, {"AUTOPILOT_SECRET": ""}), \
             patch.object(self.server.jobs, "start", return_value={"status": "accepted"}) as start:
            self.assertEqual(requests.post(self.url+"/autopilot",json={},timeout=5).status_code,202)
            start.assert_called_once_with("autopilot",None)
    def test_head_and_root_healthcheck(self):
        root = requests.get(self.url+"/",timeout=5)
        self.assertEqual(root.status_code,200)
        self.assertEqual(root.json(),{"status":"ok","service":"klipr-engine"})
        for path in ("/health","/"):
            head=requests.head(self.url+path,timeout=5)
            get=requests.get(self.url+path,timeout=5)
            self.assertEqual(head.status_code,200)
            self.assertEqual(head.headers["Content-Length"],get.headers["Content-Length"])
            self.assertEqual(head.headers["Content-Type"],"application/json; charset=utf-8")
            self.assertEqual(head.headers["Access-Control-Allow-Origin"],"*")
            self.assertIn("HEAD",head.headers["Access-Control-Allow-Methods"])
        connection=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=5)
        connection.request("HEAD","/health")
        response=connection.getresponse()
        self.assertEqual(response.status,200)
        self.assertEqual(response.read(),b"")
        connection.close()
    def test_invalid_ids_and_json(self):
        for body in ({"idea_id":0},{"idea_id":True},{"idea_id":"1"},[],None):
            response=requests.post(self.url+"/produce",data=json.dumps(body),timeout=5)
            self.assertEqual(response.status_code,400)
        self.assertEqual(requests.post(self.url+"/produce",data="{",timeout=5).status_code,400)
    def test_busy_health_and_conflict(self):
        self.server.job_lock.acquire()
        try:
            self.assertTrue(requests.get(self.url+"/health",timeout=5).json()["busy"])
            self.assertEqual(requests.post(self.url+"/produce",json={},timeout=5).status_code,409)
        finally:self.server.job_lock.release()
    def test_job_failure_releases_lock(self):
        with patch.object(self.server.service,"produce",side_effect=RuntimeError("bad job")):
            self.assertEqual(requests.post(self.url+"/produce",json={},timeout=5).status_code,500)
        self.assertFalse(self.server.job_lock.locked())
        self.assertEqual(requests.post(self.url+"/produce",json={},timeout=5).status_code,200)
    def test_service_uses_ranked_queue_and_returns_archive(self):
        db=Mock();db.get_top_queued_ideas.return_value=[{"id":91}];db.get_idea.return_value={"status":"queued"}
        db.is_posted_topic.return_value=None
        db.count_drafts_today.return_value=0;db.daily_limit.return_value=8
        db.get_settings.return_value={"mode":"ask_first","auto_publish":False,"v2_auto_publish":True}
        producer=Mock();producer.run.return_value={"id":4,"status":"waiting_ok","mp4_path":"C:/out/91.mp4"}
        with patch("db.Database",return_value=db), patch("producer.Producer",return_value=producer):
            result=StudioService().produce()
        producer.run.assert_called_once_with(91)
        self.assertEqual(result["mp4_path"],"C:/out/91.mp4")
    def test_empty_queue_returns_idle(self):
        db=Mock();db.get_top_queued_ideas.return_value=[]
        db.count_drafts_today.return_value=0;db.daily_limit.return_value=8
        db.get_settings.return_value={"v2_auto_publish":True}
        with patch("db.Database",return_value=db):self.assertEqual(StudioService().produce()["status"],"idle")


if __name__=="__main__":unittest.main()

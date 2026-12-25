"""Local automation API + autonomous autopilot.

Run:
  python engine/api_server.py
  python engine/api_server.py --once   # one scout+produce cycle, then exit

Endpoints (127.0.0.1:8001):
  GET  /health
  HEAD /health
  GET  /          -> lightweight liveness probe for UptimeRobot
  HEAD /          -> same headers as GET /, with no body
  POST /scout     {"":""}  -> runs scout_once()
  POST /produce   {"idea_id":123?} -> produces top queued idea (or given id)

Autopilot (background, same process):
  AUTOPILOT_ENABLED=true
  AUTOPILOT_INTERVAL_HOURS=2.5
  AUTOPILOT_MIN_SCORE=60
  AUTOPILOT_AUTO_PUBLISH=true (Supabase settings.auto_publish overrides)
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit
from studio_jobs import StudioJobs, progress

log = logging.getLogger("klipr.api")

V2_WRITER_MODEL = "gemini-3.5-flash-lite"
V2_REVIEWER_MODEL = "openai/gpt-oss-120b"
_V2_REVIEW_BLOCK = (
    "V2 cinematic-story drafts are review-only; publishing stays paused until "
    "visual quality is explicitly approved"
)


def public_payload(value):
    """Defense in depth: settings secrets never cross the HTTP boundary."""
    if isinstance(value, dict):
        return {k: public_payload(v) for k, v in value.items()
                if k not in {"youtube_tokens", "youtube_oauth_json", "client_secret", "refresh_token", "access_token"}}
    if isinstance(value, list):
        return [public_payload(item) for item in value]
    return value


def _draft_metadata(draft: dict[str, Any]) -> dict[str, Any]:
    """Read V2 provenance from real columns or pre-v10 embedded tags."""
    raw = draft.get("metadata")
    metadata = dict(raw) if isinstance(raw, dict) else {}
    for tag in draft.get("tags") or []:
        text = str(tag)
        if text.startswith("v2:") and "=" in text:
            key, value = text[3:].split("=", 1)
            metadata.setdefault(key.strip(), value.strip())
    return metadata


def _is_v2_draft(draft: dict[str, Any]) -> bool:
    metadata = _draft_metadata(draft)
    return (
        str(draft.get("video_mode") or "").lower() == "cinematic_story"
        or str(metadata.get("pipeline") or metadata.get("v2_pipeline") or "").lower()
        == "cinematic_story"
        or any(str(tag) in {"v2", "cinematic_story"} for tag in draft.get("tags") or [])
    )


def _is_review_only(draft: dict[str, Any]) -> bool:
    metadata = _draft_metadata(draft)
    return (
        str(draft.get("status") or "").lower() == "review"
        or str(metadata.get("status") or "").lower() == "review"
        or metadata.get("review_required") is True
        or any(str(tag) == "review_required" for tag in draft.get("tags") or [])
    )


def _v2_publish_eligibility(
    draft: dict[str, Any],
    idea: dict[str, Any],
    settings: dict[str, Any],
    db: Any,
) -> tuple[bool, str]:
    """Allow V2 auto-publish only if DB explicitly opted in and all gates pass."""
    if settings.get("v2_auto_publish") is not True:
        return False, "v2_auto_publish=false (review mode)"
    if str(draft.get("status") or "").lower() in {"rejected", "duplicate_topic"}:
        return False, "v2_draft_rejected"
    from producer import v2_duration_verified, v2_hard_qa_verified

    metadata = _draft_metadata(draft)
    if not v2_hard_qa_verified(metadata):
        return False, "v2_hard_qa_not_verified"
    if not v2_duration_verified(metadata):
        return False, "v2_duration_unverified"
    try:
        idea_id = int(idea.get("id") or draft.get("idea_id") or 0) or None
        if db.is_posted_topic(idea, exclude_idea_id=idea_id):
            return False, "duplicate_topic_already_posted"
    except Exception as exc:
        log.warning("V2 post-publish dedup unavailable, holding review: %s", exc)
        return False, "dedup_unavailable"
    try:
        if int(db.count_drafts_today()) > int(db.daily_limit()):
            return False, "daily_quota_reached"
    except Exception as exc:
        log.warning("V2 post-publish quota unavailable, holding review: %s", exc)
        return False, "quota_unavailable"
    return True, ""


def _autopilot_secrets() -> list[str]:
    """Explicit secrets that protect POST /autopilot when configured in env."""
    return [
        value.strip()
        for value in (
            os.getenv("AUTOPILOT_SECRET"),
            os.getenv("CRON_SECRET"),
            os.getenv("PUBLISH_SECRET"),
            os.getenv("KLIPR_API_SECRET"),
            os.getenv("API_SECRET"),
        )
        if isinstance(value, str) and value.strip()
    ]


def _autopilot_authorized(auth_header: str) -> bool:
    secrets = _autopilot_secrets()
    if not secrets:
        return True
    supplied = str(auth_header or "")
    return any(hmac.compare_digest(supplied, f"Bearer {secret}") for secret in secrets)


class StudioService:
    def recover_startup(self) -> None:
        from db import Database
        Database().release_all_processing()

    def eligibility(self) -> dict[str, Any]:
        from db import Database
        from config import CFG
        db = Database()
        settings = db.get_settings()
        db.recover_stale_claims()
        top = db.get_top_queued_ideas(limit=1)
        return {"today": db.count_drafts_today(), "daily_limit": db.daily_limit(),
                "enabled": settings.get("mode") == "autopilot",
                "eligible": bool(top and int(top[0].get("story_score") or 0) >= CFG.autopilot_min_score)}

    def scout(self) -> dict[str, Any]:
        from db import Database
        from scout import scout_once

        db = Database()
        progress("scouting")
        discovered = scout_once(db=db)
        new_ids = {row["id"] for row in discovered if row.get("id")}
        ideas = [row for row in db.get_top_queued_ideas(limit=400, pool=400)
                 if row["id"] in new_ids]
        return {"status": "ok", "count": len(ideas), "ideas": ideas}

    def publish(self, draft_id: int) -> dict[str, Any]:
        from producer import Producer
        progress("publishing")
        return Producer().publish_existing(draft_id)

    def produce(self, idea_id: int | None = None, min_score: int = 0) -> dict[str, Any]:
        from db import Database
        from producer import Producer

        db = Database()
        if idea_id is None:
            # Supabase is the review-mode switch. An explicit idea_id is a
            # manual render request and intentionally bypasses this hold.
            settings = db.get_settings()
            if settings.get("v2_auto_publish", False) is not True:
                log.info("Autopilot held: v2_auto_publish=%s", settings.get("v2_auto_publish", False))
                return {
                    "status": "review_hold", "draft_status": None, "mp4_path": None,
                    "reason": "v2_auto_publish=false (review mode)",
                }
        if db.count_drafts_today() >= db.daily_limit():
            return {"status": "quota_reached"}
        if idea_id is None:
            queued = db.get_top_queued_ideas(limit=1)
            if not queued:
                return {"status": "idle", "draft_status": None, "mp4_path": None}
            idea = queued[0]
            score = int(idea.get("story_score") or 0)
            if min_score and score < min_score:
                return {"status": "below_threshold", "idea_id": idea.get("id"), "story_score": score, "min_score": min_score}
            idea_id = int(idea["id"])
        idea = db.get_idea(idea_id)
        if idea is None:
            raise LookupError("Idea not found")
        if idea.get("status") != "queued":
            raise ValueError("Idea must be queued before production")
        # Final dedup gate: never produce a Short on an already-posted topic,
        # even when an explicit idea_id is supplied or an old queued row lingers.
        try:
            collision = db.is_posted_topic(idea)
        except Exception as exc:
            log.warning("Posted-topic dedup unavailable, blocking produce: %s", exc)
            return {"status": "duplicate_topic", "idea_id": idea_id, "reason": "dedup_unavailable"}
        if collision:
            title_low = str(idea.get("title") or "").lower()
            apple_hit = any(key in title_low for key in ("apple", "bullock", "isro"))
            reason = "duplicate_topic_apple_already_posted" if apple_hit else "duplicate_topic_already_posted"
            db.skip_idea(idea_id, reason)
            log.info("Produce blocked for idea %s: %s", idea_id, reason)
            return {
                "status": "duplicate_topic", "idea_id": idea_id,
                "reason": reason, "matched_topic": collision.get("title"),
            }
        draft = Producer(db=db).run(idea_id)
        if not draft:
            return {"status": "skipped", "idea_id": idea_id, "draft_status": None, "mp4_path": None}
        result = {
            "status": "ok", "idea_id": idea_id, "draft_id": draft.get("id"),
            "draft_status": draft.get("status"), "mp4_path": draft.get("mp4_path"),
            "video_url": draft.get("video_url"), "title": draft.get("title"),
        }
        if draft.get("status") == "posted" and (draft.get("publish") or {}).get("published"):
            result["publish"] = draft["publish"]
            return result
        publish_eligible = False
        if _is_v2_draft(draft) or _is_review_only(draft):
            result["metadata"] = draft.get("metadata") or {}
            publish_eligible, v2_reason = _v2_publish_eligibility(
                draft, idea, db.get_settings(), db
            )
            if not publish_eligible:
                result["publish"] = {"published": False, "reason": v2_reason}
                return result
        # Optional auto-publish when enabled by DB setting or env.
        try:
            settings = db.get_settings()
            from config import CFG
            legacy_auto_publish = settings.get("auto_publish", CFG.autopilot_auto_publish) is True
            v2_auto_publish = settings.get("v2_auto_publish") is True
            auto_publish = settings.get("mode") == "autopilot" and (
                (publish_eligible and v2_auto_publish)
                or ((not publish_eligible) and legacy_auto_publish)
            )
            can_publish = draft.get("status") in {"waiting_ok", "approved", "scheduled"} or (
                publish_eligible and draft.get("status") == "review"
            )
            if auto_publish and can_publish:
                from uploader import publish_draft
                progress("publishing")
                result["publish"] = publish_draft(db, draft, allow_v2=publish_eligible)
                if result["publish"].get("published"):
                    result["draft_status"] = "posted"
        except Exception as exc:
            log.warning("Auto-publish skipped/failed: %s", exc)
            result["publish"] = {"published": False, "reason": str(exc)}
        return result


def _is_quota_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return "429" in msg or "quota" in msg or "rate limit" in msg or "too many requests" in msg


def run_autopilot_cycle(service: StudioService, lock: threading.Lock, min_score: int) -> dict[str, Any]:
    if not lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        # Release ghost processing locks before both storage cleanup and produce,
        # so a redeploy interruption never stalls the autopilot queue.
        try:
            from db import Database
            db = Database()
            db.recover_stale_claims()
            cleanup = db.cleanup_old_render_storage(retention_days=14)
        except Exception as exc:
            log.warning("Autopilot pre-cycle recovery/cleanup skipped: %s", exc)
            cleanup = {"checked": 0, "deleted": 0, "skipped": 0, "rss_pruned": 0, "error": str(exc)[:200]}

        produce_result = service.produce(min_score=min_score)
        scout_result = {"count": 0}
        if produce_result.get("status") in {"idle", "below_threshold", "skipped", "duplicate_topic"}:
            scout_result = service.scout()
            produce_result = service.produce(min_score=min_score)
        # Spacing between runs: avoid back-to-back provider bursts on free tier.
        if produce_result.get("status") in {"ok"}:
            time.sleep(min(300, max(0, int(os.getenv("AUTOPILOT_RUN_SPACING_SECONDS", "120")))))
        return {"status": "ok", "scout": {"count": scout_result.get("count", 0)}, "produce": produce_result, "storage_cleanup": cleanup}
    except Exception as exc:
        log.exception("Autopilot cycle failed")
        if _is_quota_error(exc):
            return {"status": "quota_skipped", "error": str(exc)[:300], "retryable": True}
        return {"status": "error", "error": str(exc)}
    finally:
        lock.release()


def _autopilot_loop(server: "StudioServer", interval_hours: float, min_score: int) -> None:
    interval = max(0.25, float(interval_hours)) * 3600
    log.info("Autopilot enabled: every %.2f hours, min_score=%s", interval_hours, min_score)
    if server.stop_event.wait(15):
        return
    server.jobs.start("autopilot", boot=True)
    while not server.stop_event.is_set():
        server.next_run_at = time.time() + interval
        server.stop_event.wait(interval)
        if not server.stop_event.is_set():
            server.jobs.start("autopilot")


class StudioServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], service: StudioService | None = None):
        super().__init__(address, StudioHandler)
        self.service = service or StudioService()
        self.job_lock = threading.Lock()
        self.jobs = StudioJobs(self.job_lock)
        self.next_run_at: float | None = None
        self.stop_event = threading.Event()
        self.autopilot_thread: threading.Thread | None = None


class StudioHandler(BaseHTTPRequestHandler):
    server: StudioServer

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _reply(self, status: int, body: dict[str, Any], *, head: bool = False) -> None:
        data = json.dumps(public_payload(body), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        # HEAD keeps the exact GET headers (including the would-be body length)
        # but writes no payload, which is what monitors such as UptimeRobot send.
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if head:
            return
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            log.info("Client disconnected; the job result remains in the dashboard")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("%s - %s", self.address_string(), fmt % args)

    def _health_body(self, path: str) -> dict[str, Any]:
        if path == "/health":
            v2_auto_publish = False
            try:
                from db import Database
                v2_auto_publish = Database().get_settings().get("v2_auto_publish", False) is True
            except Exception:
                v2_auto_publish = False
            return {
                "status": "ok",
                "service": "klipr",
                "pipeline": "cinematic_story_v2",
                "revision": os.getenv("RENDER_GIT_COMMIT", ""),
                "evidence_gate_version": 1,
                "v2_auto_publish": v2_auto_publish,
                "busy": self.server.job_lock.locked(),
                "job": self.server.jobs.snapshot(),
                "next_run_at": self.server.next_run_at,
                "autopilot": bool(
                    self.server.autopilot_thread and self.server.autopilot_thread.is_alive()
                ),
            }
        return {"status": "ok", "service": "klipr-engine"}

    def _route_health(self, *, head: bool) -> None:
        path = urlsplit(self.path).path
        if path not in {"/health", "/"}:
            return self._reply(404, {"error": "Not found"}, head=head)
        self._reply(200, self._health_body(path), head=head)

    def do_GET(self) -> None:
        self._route_health(head=False)

    def do_HEAD(self) -> None:
        self._route_health(head=True)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path not in {"/scout", "/produce", "/autopilot", "/publish"}:
            return self._reply(404, {"error": "Not found"})
        if path == "/publish":
            from config import CFG
            secret = os.getenv("KLIPR_API_SECRET") or os.getenv("API_SECRET") or CFG.supabase_service_key
            supplied = self.headers.get("Authorization", "")
            if not secret or not hmac.compare_digest(supplied, f"Bearer {secret}"):
                return self._reply(401, {"error": "Unauthorized"})
        if path == "/autopilot" and not _autopilot_authorized(self.headers.get("Authorization", "")):
            return self._reply(401, {"error": "Unauthorized"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 16384:
                return self._reply(413, {"error": "Request body too large"})
            body = json.loads(self.rfile.read(size).decode("utf-8")) if size else {}
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            idea_id = body.get("draft_id") if path == "/publish" else body.get("idea_id")
            if path == "/publish" and (type(idea_id) is not int or idea_id <= 0):
                raise ValueError("draft_id must be a positive integer")
            if idea_id is not None and (type(idea_id) is not int or idea_id <= 0):
                raise ValueError("idea_id must be a positive integer")
        except (ValueError, UnicodeError) as exc:
            return self._reply(400, {"error": str(exc)})
        if type(self.server.service) is StudioService or body.get("background") is True or path in {"/autopilot", "/publish"}:
            result = self.server.jobs.start(path.lstrip("/"), idea_id)
            return self._reply(409 if result["status"] == "busy" else 202, result)
        if not self.server.job_lock.acquire(blocking=False):
            return self._reply(409, {"error": "A studio job is already running. Try again in a moment."})
        status, payload = 500, {"error": "Studio job failed. Check the engine logs for details."}
        try:
            payload = self.server.service.scout() if path == "/scout" else self.server.service.produce(idea_id)
            status = 200
        except LookupError as exc:
            status, payload = 404, {"error": str(exc)}
        except ValueError as exc:
            status, payload = 409, {"error": str(exc)}
        except Exception:
            log.exception("Studio job failed")
        finally:
            self.server.job_lock.release()
        self._reply(status, payload)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8001")))
    parser.add_argument("--once", action="store_true", help="Run one autopilot cycle and exit")
    parser.add_argument("--no-autopilot", action="store_true", help="Serve API only")
    parser.add_argument("--job", choices=("scout", "produce", "autopilot", "publish"))
    parser.add_argument("--idea-id", type=int)
    parser.add_argument("--boot", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from config import CFG
    service = StudioService()
    min_score = CFG.autopilot_min_score
    if args.job:
        try:
            if args.job == "autopilot":
                eligible = service.eligibility()
                if not eligible["enabled"] or eligible["today"] >= eligible["daily_limit"] or (args.boot and not eligible["eligible"]):
                    result = {"status": "idle", **eligible}
                else:
                    result = run_autopilot_cycle(service, threading.Lock(), min_score)
            elif args.job == "publish":
                result = service.publish(args.idea_id)
            elif args.job == "scout":
                result = service.scout()
            else:
                result = service.produce(args.idea_id)
            print(json.dumps({"result": result}), flush=True)
        except Exception:
            log.exception("Background job failed")
            raise SystemExit(1)
        return
    if args.once:
        lock = threading.Lock()
        print(json.dumps(run_autopilot_cycle(service, lock, min_score), ensure_ascii=False))
        return

    server = StudioServer((args.host, args.port), service=service)
    autopilot_enabled = (not args.no_autopilot) and bool(getattr(CFG, "autopilot_enabled", True))
    if autopilot_enabled:
        try:
            service.recover_startup()
            log.info("Startup recovery: cleared orphaned processing claims")
        except Exception:
            log.exception("Startup recovery failed (continuing)")
        interval = CFG.autopilot_interval_hours
        t = threading.Thread(target=_autopilot_loop, args=(server, interval, min_score), daemon=True, name="klipr-autopilot")
        server.autopilot_thread = t
        t.start()
    log.info("Studio API: http://%s:%s", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop_event.set()
        server.jobs.close()
        server.server_close()


if __name__ == "__main__":
    main()

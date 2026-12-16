"""Single owned, killable process tree per API instance; no orphaned render threads."""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

log = logging.getLogger("klipr.jobs")
JOB_TIMEOUT_SECONDS = 12 * 60


def progress(stage: str, **fields) -> None:
    if os.getenv("KLIPR_JOB_ID"):
        print(json.dumps({"stage": stage, **fields}), flush=True)


def stop_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=20)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=20)


class StudioJobs:
    def __init__(self, lock: threading.Lock):
        self.lock = lock
        self.state_lock = threading.Lock()
        self.current = {"stage": "idle", "job_id": None, "started_at": None, "result": None}
        self.log_tail: deque[str] = deque(maxlen=40)
        self.process = None
        self.thread = None

    def _remember(self, line: str) -> None:
        with self.state_lock:
            self.log_tail.append(line.strip()[-400:])

    def snapshot(self) -> dict:
        with self.state_lock:
            return {**self.current, "log": list(self.log_tail)}

    def start(self, kind: str, idea_id: int | None = None, boot: bool = False) -> dict:
        if not self.lock.acquire(blocking=False):
            return {"status": "busy", **self.snapshot()}
        job_id = uuid.uuid4().hex
        with self.state_lock:
            self.current = {"stage": "starting", "job_id": job_id, "started_at": time.time(), "result": None}
            self.log_tail.clear()
        try:
            env = {**os.environ, "KLIPR_JOB_ID": job_id, "PYTHONUNBUFFERED": "1"}
            args = [sys.executable, str(Path(__file__).with_name("api_server.py")), "--job", kind]
            if idea_id:
                args += ["--idea-id", str(idea_id)]
            if boot:
                args += ["--boot"]
            self.process = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            text=True, encoding="utf-8", errors="replace",
                                            start_new_session=os.name != "nt")
            self.thread = threading.Thread(target=self._watch, args=(self.process, job_id), daemon=True)
            self.thread.start()
        except Exception:
            with self.state_lock:
                self.current["stage"] = "error"
            self.lock.release()
            raise
        return {"status": "accepted", "job_id": job_id}

    def _read(self, process) -> None:
        for line in process.stdout:
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    continue
                with self.state_lock:
                    if "stage" in message:
                        self.current.update({k: v for k, v in message.items() if k in {"stage", "idea_id"}})
                    if "result" in message:
                        self.current["result"] = message["result"]
            except (ValueError, TypeError):
                self._remember(line)
                log.info("job: %s", line.rstrip())

    def _watch(self, process, job_id: str) -> None:
        reader = threading.Thread(target=self._read, args=(process,), daemon=True)
        reader.start()
        stage = "idle"
        stopped = False
        try:
            process.wait(timeout=JOB_TIMEOUT_SECONDS)
            stopped = True
            if process.returncode:
                stage = "error"
                self._remember(f"process exited with code {process.returncode}")
        except subprocess.TimeoutExpired:
            stage = "timed_out"
            stop_tree(process)
            stopped = True
            self._remember("watchdog terminated job after 12 minutes")
            log.error("Watchdog terminated stale job %s after 12 minutes", job_id)
        finally:
            if stopped:
                reader.join(timeout=2)
                if process.stdout:
                    process.stdout.close()
                try:
                    from db import Database
                    Database().recover_job(job_id)
                except Exception:
                    log.exception("Could not recover claim for %s", job_id)
                with self.state_lock:
                    self.current["stage"] = stage
                self.lock.release()
            else:
                # Never unlock a still-running owner. A supervisor restart is
                # preferable to overlapping Chromium trees / duplicate uploads.
                with self.state_lock:
                    self.current["stage"] = "termination_failed"

    def close(self) -> None:
        process = self.process
        if process and process.poll() is None:
            stop_tree(process)

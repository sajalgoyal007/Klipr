"""Worker — the always-on, zero-cost background loop.

Every cycle:
  1. Runs the Deep Scout funnel (wide discovery → Top-4/5 daily shortlist).
  2. Counts drafts generated today and compares against settings.daily_limit.
  3. Picks the highest story-score queued ideas and runs the Producer until the
     daily cap is hit.

It is safe to run several workers, but one is enough. Use pm2/systemd/Task
Scheduler to keep it alive. `--once` is handy for free cron schedulers.

Examples:
  python worker.py                  # continuous
  python worker.py --once           # scout + produce what fits, then exit
  python worker.py --skip-scout     # only render the current shortlist
  python worker.py --scout-only     # only run discovery + curation
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from types import FrameType

from config import CFG, Config
from db import Database
from producer import Producer
from scout import curate_daily_top, scout_once
from utils import setup_logging

log = logging.getLogger("klipr.worker")

_stop = False


def _handle_signal(signum: int, _frame: FrameType | None) -> None:
    global _stop
    log.info("Signal %s received — finishing current job and stopping", signum)
    _stop = True


def describe_config(config: Config) -> None:
    log.info(
        "Config · LLM:%s · Visuals:%s · YouTubeAPI:%s · Voice:%s · Whisper:%s · "
        "Top-N:%s/day · QA:%s",
        "on" if config.llm_base_url else "fallback-writer",
        "pexels" if config.pexels_api_key else "pollinations+wikimedia+gradients",
        "on" if config.youtube_api_key else "yt-dlp-fallback",
        config.tts_voice,
        config.whisper_model,
        config.daily_top_n,
        f"{config.qa_min_score}/100",
    )


def produce_up_to_limit(db: Database, config: Config) -> int:
    settings = db.get_settings()
    limit = db.daily_limit()
    generated = db.count_drafts_today()
    remaining = limit - generated
    log.info("Daily generation %s/%s · %s slot(s) left", generated, limit, max(0, remaining))
    if remaining <= 0:
        return 0

    # Keep the queue honest even on --skip-scout cycles.
    curate_daily_top(db, config)

    produced = 0
    producer = Producer(db, config)
    for _ in range(remaining):
        if _stop:
            break
        queued = db.get_top_queued_ideas(limit=1)
        if not queued:
            break
        idea = queued[0]
        log.info(
            "Picked idea %s (%s/100 · %s)",
            idea["id"], idea.get("story_score") or 0, idea["title"][:60],
        )
        try:
            draft = producer.run(idea["id"])
            if draft:
                produced += 1
                if draft.get("status") == "posted":
                    continue
                if draft.get("status") in {"scheduled", "approved", "waiting_ok"}:
                    from uploader import publish_draft
                    publish_draft(db, draft)
                else:
                    from api_server import _is_v2_draft, _is_review_only, _v2_publish_eligibility
                    from uploader import publish_draft
                    if _is_v2_draft(draft) or _is_review_only(draft):
                        eligible, _reason = _v2_publish_eligibility(draft, idea, settings, db)
                        if eligible:
                            publish_draft(db, draft, allow_v2=True)
        except Exception:
            # Producer already marked the idea as skipped; move to the next one.
            log.exception("Producer failed for idea %s — continuing", idea["id"])
    return produced


def run_cycle(db: Database, config: Config, do_scout: bool = True,
              do_produce: bool = True) -> None:
    if do_scout:
        try:
            scout_once(db, config)
        except Exception:
            log.exception("Scout cycle failed — will retry next interval")
    if do_produce:
        try:
            produce_up_to_limit(db, config)
        except Exception:
            log.exception("Producer cycle failed — will retry next interval")


def main() -> int:
    parser = argparse.ArgumentParser(description="Klipr continuous worker")
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    parser.add_argument("--skip-scout", action="store_true", help="do not scan channels")
    parser.add_argument("--scout-only", action="store_true", help="only scan channels")
    parser.add_argument("--interval", type=int, default=0,
                        help="seconds between cycles (default: WORKER_POLL_SECONDS)")
    args = parser.parse_args()

    config = CFG
    setup_logging(config.log_level)
    describe_config(config)

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        db = Database(config)
    except Exception as exc:
        log.error("Cannot start worker: %s", exc)
        return 1

    interval = args.interval or config.worker_poll_seconds
    last_scout = 0.0

    while not _stop:
        now = time.time()
        should_scout = (not args.skip_scout) and (
            args.once
            or args.scout_only
            or (now - last_scout) >= config.scout_interval_minutes * 60
        )
        run_cycle(
            db, config,
            do_scout=should_scout,
            do_produce=not args.scout_only,
        )
        if should_scout:
            last_scout = now
        if args.once:
            break
        for _ in range(interval):
            if _stop:
                break
            time.sleep(1)

    log.info("Worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())

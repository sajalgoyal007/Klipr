"""Credit budget: Cloudflare tile estimates, visual profiles and usage ledger.

Neuron numbers are *conservative estimates*: FLUX output tiles are rounded up
per axis at 26.05 neurons per 512x512 tile, and each 512x512 input reference
tile costs 5.37 neurons. Cloudflare's invoice remains the source of truth. The
ledger records actual request counts and Groq rate-limit headers so production
burn is visible in `controller_logs` instead of guessed.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import CFG, Config

log = logging.getLogger("klipr.quota")

NEURONS_PER_512_TILE = 5.37  # input reference tile
NEURONS_PER_512_OUTPUT_TILE = 26.05  # FLUX output tile
TILE = 512
V2_PROFILES: dict[str, dict[str, Any]] = {
    "balanced": {"hero": (720, 1280), "insert": (512, 896), "ref_max": 384},
    "economy": {"hero": (512, 896), "insert": (512, 896), "ref_max": 384},
    "premium": {"hero": (864, 1536), "insert": (720, 1280), "ref_max": 384},
}
_SIZE_RE = re.compile(r"^\s*(\d{3,4})\s*[xX×]\s*(\d{3,4})\s*$")
_GROQ_HEADER_NAMES = (
    "x-ratelimit-remaining-requests",
    "x-ratelimit-limit-requests",
    "x-ratelimit-remaining-tokens",
    "retry-after",
)


def parse_size(value: str | None, default: tuple[int, int]) -> tuple[int, int]:
    """Parse a WxH override, accepting only sensible 9:16-ish portrait sizes."""
    match = _SIZE_RE.match(str(value or ""))
    if not match:
        return default
    width, height = int(match.group(1)), int(match.group(2))
    ratio = width / height if height else 0.0
    if width < 384 or height < 640 or not (0.45 <= ratio <= 0.70):
        return default
    return width, height


def hero_size(config: Config = CFG) -> tuple[int, int]:
    return parse_size(getattr(config, "v2_hero_size", ""), (720, 1280))


def visual_profile(
    config: Config = CFG, name: str | None = None
) -> dict[str, Any]:
    """Return the active V2 visual resolution budget."""
    chosen = str(name or getattr(config, "v2_visual_profile", "balanced") or "balanced").strip().lower()
    if chosen not in V2_PROFILES:
        chosen = "balanced"
    base = dict(V2_PROFILES[chosen])
    base["name"] = chosen
    base["hero"] = hero_size(config) if chosen == "balanced" else base["hero"]
    base["ref_max"] = 384  # one input tile for every reference image
    return base


def estimate_flux_neurons(
    width: int, height: int, *, ref_count: int = 0, model: str = ""
) -> float:
    """Conservative tile-rounded Cloudflare neuron estimate for one FLUX plate.

    Output tiles are counted per axis (``ceil(w/512) * ceil(h/512)``) at
    26.05 neurons/tile; each 512x512 input reference tile adds 5.37 neurons.
    """
    tiles = max(1, math.ceil(int(width) / TILE)) * max(1, math.ceil(int(height) / TILE))
    return round(
        tiles * NEURONS_PER_512_OUTPUT_TILE
        + max(0, int(ref_count)) * NEURONS_PER_512_TILE,
        2,
    )


def estimate_short_neurons(
    profile_name: str = "balanced",
    *,
    shots: int = 6,
    hero_count: int = 4,
    ref_count: int = 4,
    config: Config = CFG,
) -> float:
    """Conservative CF neuron estimate for one complete 6-plate V2 Short.

    Sums the exact per-plate output tile cost across hero and insert plates,
    plus 5.37 neurons for each input reference tile. Defaults assume a
    conservative 4 hero / 2 insert mix (hook, reveal and continuity plates).
    """
    profile = visual_profile(config, profile_name)
    width, height = profile["hero"]
    insert_w, insert_h = profile["insert"]
    heroes = min(max(0, int(hero_count)), max(0, int(shots)))
    inserts = max(0, int(shots)) - heroes
    return round(
        heroes * estimate_flux_neurons(width, height)
        + inserts * estimate_flux_neurons(insert_w, insert_h)
        + max(0, int(ref_count)) * NEURONS_PER_512_TILE,
        2,
    )


def balance_thresholds(config: Config = CFG) -> tuple[float, float]:
    """`(economy_need, balanced_need)` estimated neurons per pending Short."""
    economy = float(getattr(config, "v2_economy_neuron_threshold", 0) or 0)
    balanced = float(getattr(config, "v2_balanced_neuron_threshold", 0) or 0)
    return (
        economy if economy > 0 else estimate_short_neurons("economy", config=config) * 1.25,
        balanced if balanced > 0 else estimate_short_neurons("balanced", config=config) * 1.25,
    )


def choose_visual_profile(
    remaining_neurons: float | int | None,
    pending_shorts: int | None,
    config: Config = CFG,
) -> str:
    """Downgrade to economy when CF daily headroom per Short gets tight.

    Balanced is the credit-safe ceiling: this helper never auto-upgrades to
    premium. Pass ``remaining_neurons=None`` or generous headroom to keep the
    configured default.
    """
    if remaining_neurons is None:
        return str(getattr(config, "v2_visual_profile", "balanced") or "balanced")
    pending = max(1, int(pending_shorts or 1))
    per_short = max(0.0, float(remaining_neurons)) / pending
    economy_need, balanced_need = balance_thresholds(config)
    if per_short >= balanced_need:
        return "balanced"
    if per_short >= economy_need:
        return "economy"
    log.warning(
        "V2 CF neuron headroom critical (%.1f/pending Short, economy need %.1f); using economy",
        per_short, economy_need,
    )
    return "economy"


def groq_rate_headers(response: Any) -> dict[str, str]:
    """Read only Groq rate-limit metadata; never credentials or body contents."""
    headers = getattr(response, "headers", None) or {}
    out: dict[str, str] = {}
    for name in _GROQ_HEADER_NAMES:
        try:
            raw = headers.get(name) or headers.get(name.title())
        except AttributeError:
            raw = None
        if raw is not None and str(raw).strip():
            out[name] = str(raw).strip()
    return out


def retry_after_seconds(response: Any) -> float | None:
    headers = getattr(response, "headers", None) or {}
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except AttributeError:
        return None
    if raw is None:
        return None
    try:
        return max(0.0, float(str(raw).strip()))
    except (TypeError, ValueError):
        return None


def _ledger_file(config: Config) -> Path:
    return Path(getattr(config, "temp_dir", Path("./.work"))) / "v2_quota_ledger" / (
        datetime.now(timezone.utc).strftime("%Y-%m-%d") + ".jsonl"
    )


def record_quota_ledger(payload: dict[str, Any], config: Config = CFG) -> dict[str, Any]:
    """Persist one compact usage row to controller_logs and the local daily log."""
    line = "V2_QUOTA " + " ".join(f"{k}={v}" for k, v in payload.items() if v is not None)
    log.info(line)
    try:
        from db import Database

        Database(config).client.table("controller_logs").insert({
            "draft_id": payload.get("draft_id"),
            "passed": False,
            "quality_score": 0,
            "checks": {"v2_quota_ledger": dict(payload)},
            "reason": line[:500],
        }).execute()
    except Exception as exc:
        log.warning("Could not write V2 quota ledger to controller_logs (%s)", exc)
    try:
        path = _ledger_file(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        log.warning("Could not write local V2 quota ledger (%s)", exc)
    return payload


def daily_remaining_neurons(config: Config = CFG) -> float | None:
    """Estimated remaining CF neurons today, or env override when provided."""
    override = os.getenv("V2_REMAINING_NEURONS", "").strip()
    if override:
        try:
            return max(0.0, float(override))
        except ValueError:
            pass
    budget = float(getattr(config, "v2_daily_neuron_budget", 10_000) or 10_000)
    used = 0.0
    path = _ledger_file(config)
    if path.is_file():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                used += float(row.get("estimated_neurons") or 0.0)
        except (ValueError, OSError):
            pass
    return max(0.0, budget - used)


__all__ = [
    "NEURONS_PER_512_TILE", "NEURONS_PER_512_OUTPUT_TILE", "V2_PROFILES", "parse_size", "hero_size",
    "visual_profile", "estimate_flux_neurons", "estimate_short_neurons",
    "balance_thresholds", "choose_visual_profile", "groq_rate_headers",
    "retry_after_seconds", "record_quota_ledger", "daily_remaining_neurons",
]

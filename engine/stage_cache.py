"""Content-addressed V2 stage cache, scoped to one idea/job workspace.

Every cached artifact is keyed by the exact inputs that produced it, so a
different story, script, seed, resolution, model or reference image can never
reuse another job's asset. Invalid or truncated files are deleted on read.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
from pathlib import Path
from typing import Any

from PIL import Image

log = logging.getLogger("klipr.stage_cache")

MIN_VOICE_BYTES = 1_000
MIN_VOICE_SECONDS = 3.0
MIN_PLATE_BYTES = 1_000


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def narration_hash(model: str, voice: str, script: str) -> str:
    """Deterministic key for one continuous narration request."""
    return _digest(f"{model}|{voice}|{script}")


def plate_hash(
    model: str, width: int, height: int, seed: int, ref_hash: str, prompt: str
) -> str:
    """Deterministic key for one FLUX plate (including its reference bytes)."""
    return _digest(f"{model}|{int(width)}x{int(height)}|{int(seed)}|{ref_hash or ''}|{prompt}")


def raw_bytes_hash(payload: bytes | None) -> str:
    """Hash raw reference image bytes for plate cache keys."""
    return hashlib.sha256(payload).hexdigest() if payload else ""


def workspace_cache(config: Any, idea_id: int) -> Path:
    """Stable per-idea job workspace folder that survives a single run cleanup."""
    root = Path(getattr(config, "temp_dir", Path("./.work")))
    return (root / "v2_stage_cache" / f"idea-{int(idea_id)}").resolve()


def _valid_image_file(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size < MIN_PLATE_BYTES:
            return False
        with Image.open(path) as probe:
            probe.verify()
        with Image.open(path) as image:
            width, height = image.size
        return width >= 320 and height >= 568 and height >= width
    except Exception:
        return False


def _valid_voice_file(path: Path, min_seconds: float = MIN_VOICE_SECONDS) -> bool:
    try:
        from media import probe_duration

        if not path.is_file() or path.stat().st_size < MIN_VOICE_BYTES:
            return False
        return float(probe_duration(path) or 0.0) >= min_seconds
    except Exception:
        return False


class StageCache:
    """Content-addressed cache for narration and FLUX plates of one idea."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else None
        self.voice_dir = self.root / "voice" if self.root else None
        self.plate_dir = self.root / "plates" if self.root else None

    def get_voice(
        self, key: str, *, min_seconds: float = MIN_VOICE_SECONDS
    ) -> tuple[Path, dict[str, Any]] | None:
        if self.voice_dir is None:
            return None
        audio = self.voice_dir / f"{key}.wav"
        meta_path = self.voice_dir / f"{key}.json"
        if not _valid_voice_file(audio, min_seconds):
            audio.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            return None
        meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                meta = {}
        return audio, meta

    def put_voice(
        self,
        key: str,
        source: Path,
        *,
        model: str = "",
        voice: str = "",
        boundaries: list[dict[str, Any]] | None = None,
        min_seconds: float = MIN_VOICE_SECONDS,
    ) -> None:
        if self.voice_dir is None or not _valid_voice_file(source, min_seconds):
            return
        self.voice_dir.mkdir(parents=True, exist_ok=True)
        target = self.voice_dir / f"{key}.wav"
        temp = self.voice_dir / f"{key}.tmp.wav"
        try:
            shutil.copy2(source, temp)
            temp.replace(target)
            meta = {
                "key": key,
                "model": model,
                "voice": voice,
                "size": target.stat().st_size,
                "boundaries": boundaries or [],
            }
            (self.voice_dir / f"{key}.json").write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            log.warning("Could not cache narration %s: %s", key[:12], exc)
            temp.unlink(missing_ok=True)

    def get_plate(self, key: str) -> Path | None:
        if self.plate_dir is None:
            return None
        for suffix in (".png", ".webp", ".jpg"):
            path = self.plate_dir / f"{key}{suffix}"
            if path.is_file():
                if _valid_image_file(path):
                    return path
                path.unlink(missing_ok=True)
        return None

    def put_plate(self, key: str, source: Path) -> None:
        if self.plate_dir is None or not _valid_image_file(source):
            return
        self.plate_dir.mkdir(parents=True, exist_ok=True)
        target = self.plate_dir / f"{key}{source.suffix or '.png'}"
        temp = self.plate_dir / f"{key}.tmp{source.suffix or '.png'}"
        try:
            shutil.copy2(source, temp)
            temp.replace(target)
        except OSError as exc:
            log.warning("Could not cache FLUX plate %s: %s", key[:12], exc)
            temp.unlink(missing_ok=True)


__all__ = [
    "StageCache", "workspace_cache", "narration_hash", "plate_hash",
    "raw_bytes_hash",
]

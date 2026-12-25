"""V2 voice, word alignment and cinematic audio mix (512 MB-safe).

Gemini 3.8 Flash TTS is the primary narrator; Edge is used only when Gemini
fails or is quota-blocked. Word timings come from Groq Whisper verbose_json and
are projected onto the exact approved Devanagari script. The final mix uses
three stems and single-threaded FFmpeg filters.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import math
import re
import shutil
import statistics
import subprocess
import time
import unicodedata
import wave
from difflib import SequenceMatcher
from array import array
from pathlib import Path
from typing import Any

import requests

from config import CFG, Config
from media import probe_duration
from stage_cache import StageCache, narration_hash
from utils import run_command

try:  # edge-tts is a declared dependency but keep imports side-effect free
    import edge_tts
except ImportError:  # pragma: no cover - exercised only on stripped installs
    edge_tts = None  # type: ignore[assignment]

log = logging.getLogger("klipr.v2_audio")

GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_TTS_MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")
GEMINI_VOICES = ("Kore", "Puck", "Algenib")
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"

# Style lives in metadata, never in the spoken transcript.
VOICE_STYLE = (
    "natural bolchal North Indian Hindi, warm curious friend tone, "
    "slightly brisk storytelling pace, continuous phrases without awkward "
    "mid-phrase pauses, brief pause only at the reveal"
)
EDGE_VOICE = "hi-IN-MadhurNeural"
EDGE_RATE = "+18%"
EDGE_PITCH = "-3Hz"

GROQ_TRANSCRIPTION_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_WHISPER_MODEL = "whisper-large-v3"
SAMPLE_RATE = 48_000
_PUNCT = re.compile(r"^[\s\u0900-\u0902\u093c\u094d\u0964\u0965.,!?;:'\"()\[\]{}।॥-]+|[\s\u0900-\u0902\u093c\u094d\u0964\u0965.,!?;:'\"()\[\]{}।॥-]+$")


def _gemini_key(config: Config) -> str:
    return str(getattr(config, "gemini_api_key", "") or "").strip()


def _groq_key(config: Config) -> str:
    return str(getattr(config, "groq_api_key", "") or "").strip()


def _sarvam_key(config: Config) -> str:
    return str(getattr(config, "sarvam_api_key", "") or "").strip()


def _sarvam_model(config: Config) -> str:
    return str(getattr(config, "sarvam_tts_model", "") or "bulbul:v4-flash").strip()


def _sarvam_speaker(config: Config) -> str:
    return str(getattr(config, "sarvam_tts_speaker", "") or "kabir_hi_conversational").strip()


def _retry_delay(response: requests.Response | None, attempt: int) -> float:
    if response is not None:
        raw = response.headers.get("Retry-After") or response.headers.get("retry-after")
        if raw:
            try:
                return max(0.0, float(str(raw).strip()))
            except (TypeError, ValueError):
                pass
    return 3.0 if attempt <= 0 else 8.0


def _looks_like_container(path: Path) -> bool:
    try:
        head = path.read_bytes()[:16]
    except Exception:
        return False
    return (
        len(head) >= 4
        and (
            head[:4] == b"RIFF"
            or head[:4] == b"OggS"
            or head[:4] == b"fLaC"
            or head[:3] == b"ID3"
            or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xf1")
        )
    )


def _normalize_for_whisper(audio_path: Path, config: Config) -> tuple[Path, str]:
    """Convert VO to small 16k mono audio for Groq Whisper upload."""
    out = audio_path.with_suffix(".whisper.mp3")
    run_command(
        [
            config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-threads", "1",
            "-i", str(audio_path),
            "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "libmp3lame", "-b:a", "48k",
            str(out),
        ],
        timeout=120,
    )
    if not out.exists() or out.stat().st_size <= 0 or not _looks_like_container(out):
        raise RuntimeError(f"Normalized Whisper audio invalid (size={out.stat().st_size if out.exists() else 0})")
    return out, "audio/mpeg"


def _interaction_payload(script: str, model: str, voice: str) -> dict[str, Any]:
    """Separate the exact transcript from the speech style annotation.

    This is the live-verified Gemini 3.8 `v1beta/interactions` shape: the spoken
    `text` remains exactly the approved script while `speech_metadata.style`
    carries all delivery directions.
    """
    return {
        "model": model,
        "input": [
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": script,
                        "annotations": [
                            {
                                "type": "speech_metadata",
                                "speaker": voice,
                                "style": VOICE_STYLE,
                            }
                        ],
                    }
                ],
            }
        ],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }


def _decode_audio_payload(value: Any) -> bytes | None:
    """Decode a base64 audio part from ``steps[].content[].data`` or a dict."""
    if isinstance(value, dict):
        for key in ("data", "audio", "bytes", "bytesBase64Encoded", "inline_data"):
            if key in value:
                found = _decode_audio_payload(value[key])
                if found:
                    return found
        return None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    raw = "".join(raw.split())
    if len(raw) < 512:
        return None
    try:
        decoded = base64.b64decode(raw, validate=False)
    except (ValueError, TypeError, binascii.Error):
        return None
    return decoded or None


def _looks_like_audio(payload: bytes) -> bool:
    return (
        len(payload) > 1_000
        and (
            payload[:4] == b"RIFF"
            or payload[:3] == b"ID3"
            or payload[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
            or payload[:4] in (b"OggS", b"fLaC")
        )
    )


def _extract_interaction_audio(body: Any, depth: int = 0) -> bytes | None:
    """Find the first audio blob in an interactions response."""
    if depth > 10 or body is None:
        return None
    if isinstance(body, dict):
        for step in body.get("steps") or []:
            for item in (step.get("content") or []) if isinstance(step, dict) else []:
                if not isinstance(item, dict):
                    continue
                for key in ("data", "audio", "inline_data", "inlineData"):
                    if key in item:
                        found = _decode_audio_payload(item[key])
                        if found and _looks_like_audio(found):
                            return found
        for key in ("data", "audio", "inline_data", "inlineData", "output"):
            if key in body:
                found = _decode_audio_payload(body[key])
                if found and _looks_like_audio(found):
                    return found
        for value in body.values():
            found = _extract_interaction_audio(value, depth + 1)
            if found:
                return found
    elif isinstance(body, list):
        for value in body:
            found = _extract_interaction_audio(value, depth + 1)
            if found:
                return found
    return None


def _extract_interaction_boundaries(body: Any, depth: int = 0) -> list[dict]:
    """Collect optional word timings if the interaction returned them."""
    words: list[dict] = []
    if depth > 10:
        return words
    if isinstance(body, dict):
        for key in ("words", "timings", "word_boundaries"):
            value = body.get(key)
            if isinstance(value, list):
                for item in value:
                    if not isinstance(item, dict):
                        continue
                    word = item.get("word") or item.get("text")
                    start = item.get("start") or item.get("startTime")
                    end = item.get("end") or item.get("endTime")
                    if word and start is not None and end is not None:
                        words.append(
                            {"word": str(word), "start": float(start), "end": float(end)}
                        )
                if words:
                    return words
        for value in body.values():
            words = _extract_interaction_boundaries(value, depth + 1)
            if words:
                return words
    elif isinstance(body, list):
        for value in body:
            words = _extract_interaction_boundaries(value, depth + 1)
            if words:
                return words
    return []


def _write_audio_bytes(payload: bytes, destination: Path, config: Config) -> None:
    """Persist TTS bytes as a mono 24 kHz WAV for downstream processing."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if payload[:4] == b"RIFF" and payload[8:12] == b"WAVE":
        destination.write_bytes(payload)
        return
    source = destination.with_suffix(".tts_source")
    source.write_bytes(payload)
    try:
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source), "-vn", "-ac", "1", "-ar", "24000",
                "-c:a", "pcm_s16le", str(destination),
            ],
            timeout=180,
        )
    finally:
        source.unlink(missing_ok=True)
    if not destination.exists() or destination.stat().st_size < 1_000:
        raise RuntimeError("Could not decode Gemini TTS audio into WAV")


def _sarvam_tts(
    script: str, destination: Path, config: Config
) -> dict[str, Any]:
    """Optional env-gated Sarvam AI Bulbul V4 Flash Hindi TTS primary."""
    key = _sarvam_key(config)
    if not key:
        raise RuntimeError("SARVAM_API_KEY is not configured")
    model = _sarvam_model(config)
    speaker = _sarvam_speaker(config)
    payload = {
        "inputs": [script],
        "target_language_code": "hi-IN",
        "model": model,
        "speaker": speaker,
        "speech_sample_rate": SAMPLE_RATE,
    }
    timeout = max(45, int(getattr(config, "llm_timeout", 90) or 90))
    response = requests.post(
        SARVAM_TTS_URL,
        headers={"Content-Type": "application/json", "api-subscription-key": key},
        json=payload,
        timeout=timeout,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Sarvam TTS returned HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError("Sarvam TTS returned non-JSON response") from exc
    audios = body.get("audios") if isinstance(body, dict) else None
    audio = _decode_audio_payload(audios[0]) if isinstance(audios, list) and audios else None
    if audio is None or not _looks_like_audio(audio):
        raise RuntimeError("Sarvam TTS returned no valid audio")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = destination.with_suffix(".sarvam_source")
    source.write_bytes(audio)
    try:
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source), "-vn", "-ac", "1", "-ar", "24000",
                "-c:a", "pcm_s16le", str(destination),
            ],
            timeout=180,
        )
    finally:
        source.unlink(missing_ok=True)
    if not destination.exists() or destination.stat().st_size < 1_000:
        raise RuntimeError("Could not decode Sarvam TTS audio into WAV")
    return {"engine": "sarvam", "model": model, "voice": speaker}


async def _edge_stream(script: str, output: Path) -> list[dict]:
    """Stream Edge neural audio plus real WordBoundary timings."""
    if edge_tts is None:
        raise RuntimeError("edge-tts is not installed")
    boundaries: list[dict] = []
    try:
        communicate = edge_tts.Communicate(
            script, EDGE_VOICE, rate=EDGE_RATE, pitch=EDGE_PITCH,
            boundary="WordBoundary",
        )
    except TypeError:  # pragma: no cover - edge-tts < 7 compatibility
        communicate = edge_tts.Communicate(
            script, EDGE_VOICE, rate=EDGE_RATE, pitch=EDGE_PITCH
        )
    with output.open("wb") as handle:
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                handle.write(chunk.get("data", b""))
            elif chunk.get("type") == "WordBoundary":
                offset = float(chunk.get("offset", 0)) / 10_000_000
                duration = float(chunk.get("duration", 0)) / 10_000_000
                boundaries.append(
                    {
                        "word": str(chunk.get("text", "")),
                        "start": round(offset, 3),
                        "end": round(offset + duration, 3),
                    }
                )
    return boundaries


def _edge_fallback(script: str, destination: Path, config: Config) -> dict[str, Any]:
    """Quota-blocked Gemini: synthesize with Edge only as a last resort."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = destination.with_suffix(".edge.mp3")
    boundaries: list[dict] = []
    try:
        boundaries = asyncio.run(_edge_stream(script, source))
        if not source.exists() or source.stat().st_size < 1_000:
            raise RuntimeError("edge-tts produced an empty audio file")
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source), "-vn", "-ac", "1", "-ar", "24000",
                "-c:a", "pcm_s16le", str(destination),
            ],
            timeout=180,
        )
    except Exception as exc:
        log.warning("Edge TTS fallback failed: %s: %s", exc.__class__.__name__, exc)
        raise
    finally:
        source.unlink(missing_ok=True)
    log.warning("Gemini TTS unavailable — used edge-tts %s fallback (boundaries=%s)", EDGE_VOICE, len(boundaries))
    return {
        "path": destination,
        "engine": "edge-tts",
        "model": EDGE_VOICE,
        "boundaries": boundaries,
        "edge_boundary_error": "" if boundaries else "edge-tts returned no WordBoundary events",
    }


# Shorts #51-#59 stayed around 222-279 Hz fundamental and -14.85 to -16.21
# LUFS-I; Short #60 drifted to ~134 Hz / -19.3 dBFS RMS on a voice fallback.
_VOICE_F0_MIN_HZ = 200.0
_VOICE_F0_MAX_HZ = 310.0
# Sarvam kabir_hi_conversational naturally speaks around 120 Hz; keep its own
# band so primary TTS does not trigger a false fallback-pitch warning.
_SARVAM_VOICE_F0_MIN_HZ = 100.0
_SARVAM_VOICE_F0_MAX_HZ = 260.0
_VOICE_RMS_MIN_DBFS = -19.0
_VOICE_RMS_MAX_DBFS = -10.0


def _voice_acoustics(path: Path, config: Config) -> dict[str, float | None]:
    """Measure decoded voice RMS (dBFS) and median fundamental frequency (Hz)."""
    try:
        proc = subprocess.run(
            [config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-i", str(path),
             "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90,
        )
    except Exception as exc:
        log.warning("V2 voice acoustics probe failed: %s", exc)
        return {"rms_dbfs": None, "f0_hz": None}
    if proc.returncode != 0 or len(proc.stdout) < 8000:
        return {"rms_dbfs": None, "f0_hz": None}
    pcm = array("h")
    pcm.frombytes(proc.stdout[: (len(proc.stdout) // 2) * 2])
    mean_sq = sum(x * x for x in pcm) / len(pcm)
    rms_dbfs = 20.0 * math.log10(max(1e-6, math.sqrt(mean_sq) / 32768.0))
    rate = 8000
    frame = int(0.04 * rate)
    step = max(frame, len(pcm) // 12)
    f0_values: list[float] = []
    for start in range(0, max(0, len(pcm) - frame), step):
        seg = pcm[start : start + frame]
        avg = sum(seg) / len(seg)
        centered = [float(x - avg) for x in seg]
        if sum(x * x for x in centered) / len(centered) < 400.0 ** 2:
            continue
        best_lag, best_corr = 0, 0.0
        for lag in range(int(rate / _VOICE_F0_MAX_HZ), int(rate / 90.0) + 1):
            denom = sum(x * x for x in centered[: len(centered) - lag]) or 1.0
            corr = sum(
                centered[i] * centered[i + lag] for i in range(len(centered) - lag)
            ) / denom
            if corr > best_corr:
                best_corr, best_lag = corr, lag
        if best_lag and best_corr > 0.45:
            f0_values.append(rate / best_lag)
    f0_hz = statistics.median(f0_values) if f0_values else None
    return {"rms_dbfs": round(rms_dbfs, 2), "f0_hz": round(f0_hz, 1) if f0_hz else None}


def _log_voice_runtime(
    result: dict[str, Any], config: Config, *, stats: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Log exact runtime voice params and warn on fallback / acoustic drift."""
    acoustics = _voice_acoustics(Path(result["path"]), config)
    engine = str(result.get("engine") or "")
    model = str(result.get("model") or "")
    voice = str(result.get("voice") or model)
    if engine == "gemini":
        params = f"style={VOICE_STYLE!r}"
    elif engine == "sarvam":
        params = f"model={model} speaker={voice} language=hi-IN"
    else:
        params = f"voice={EDGE_VOICE} rate={EDGE_RATE} pitch={EDGE_PITCH}"
    runtime = f"{engine}:{model or voice} ({params})"
    log.info(
        "V2 voice runtime: engine=%s model=%s voice=%s params=%s "
        "rms_dbfs=%s f0_hz=%s cache_hit=%s tts_requests=%s boundaries=%s",
        engine, model, voice, params, acoustics["rms_dbfs"], acoustics["f0_hz"],
        result.get("cache_hit"), result.get("tts_requests"), len(result.get("boundaries") or []),
    )
    warnings: list[str] = []
    f0 = acoustics["f0_hz"]
    rms = acoustics["rms_dbfs"]
    f0_note = ""
    if engine == "edge-tts":
        warnings.append("tts_fallback:edge-tts")
        f0_note = (
            f"Measured F0={f0} Hz. Expected F0 drift from edge-tts fallback "
            f"{EDGE_VOICE} rate={EDGE_RATE} pitch={EDGE_PITCH} "
            "(Gemini/Sarvam primary TTS unavailable or quota-blocked); "
            "warning-only, never hard-fails the draft."
        )
        log.warning(
            "V2 voice fallback guard: edge-tts %s (%s) used — pitch/loudness "
            "may drift from approved primary TTS. %s", voice, params, f0_note,
        )
    f0_min, f0_max = (
        (_SARVAM_VOICE_F0_MIN_HZ, _SARVAM_VOICE_F0_MAX_HZ)
        if engine == "sarvam"
        else (_VOICE_F0_MIN_HZ, _VOICE_F0_MAX_HZ)
    )
    if f0 is not None and not (f0_min <= f0 <= f0_max):
        warnings.append(f"voice_pitch_out_of_bounds:{f0}Hz")
    if rms is not None and not (_VOICE_RMS_MIN_DBFS <= rms <= _VOICE_RMS_MAX_DBFS):
        warnings.append(f"voice_loudness_out_of_bounds:{rms}dBFS")
    if warnings:
        log.warning("V2 voice drift guard: %s", "; ".join(warnings))
    result["voice_warnings"] = warnings
    result["voice_acoustics"] = acoustics
    result["voice_runtime"] = runtime
    result["voice_f0_note"] = f0_note
    if stats is not None:
        stats.update({
            "voice_warnings": list(warnings),
            "voice_acoustics": dict(acoustics),
            "voice_runtime": runtime,
            "voice_f0_note": f0_note,
            "tts_engine": engine,
            "tts_model": model or voice,
        })
    return result


def synthesize_v2_voice(
    script: str,
    destination: Path,
    config: Config = CFG,
    *,
    cache_dir: Path | None = None,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Speak the exact script with Sarvam/Gemini TTS (Edge as last resort).

    Sarvam Bulbul V4 Flash is primary when ``SARVAM_API_KEY`` is set, followed by
    Gemini 3.8 Flash TTS and Edge as fallbacks. One continuous request per Short;
    a content-addressed stage cache keyed by sha256(model|voice|script) skips
    regeneration on retry/resume in the same idea workspace. The returned dict
    always has ``path``, ``engine``, ``model``, ``boundaries``, ``tts_requests``
    and ``cache_hit``. Style directions are sent as ``speech_metadata`` only;
    the spoken transcript is byte-for-byte the approved script.
    """
    script = " ".join(str(script or "").split())
    if not script:
        raise RuntimeError("Cannot synthesize an empty voiceover")
    destination.parent.mkdir(parents=True, exist_ok=True)
    cache = StageCache(cache_dir) if (
        cache_dir is not None and getattr(config, "v2_stage_cache_enabled", True)
    ) else StageCache(None)
    key = _gemini_key(config)
    sarvam_key = _sarvam_key(config)
    sarvam_model = _sarvam_model(config)
    sarvam_speaker = _sarvam_speaker(config)
    errors: list[str] = []
    tts_requests = 0

    if sarvam_key:
        sarvam_hit = cache.get_voice(
            narration_hash(sarvam_model, sarvam_speaker, script)
        )
        if sarvam_hit is not None:
            cached_path, meta = sarvam_hit
            shutil.copy2(cached_path, destination)
            boundaries = list(meta.get("boundaries") or [])
            log.info(
                "V2 voice cache hit: sarvam %s/%s (tts_requests=0)",
                sarvam_model, sarvam_speaker,
            )
            result = {
                "path": destination, "engine": "sarvam", "model": sarvam_model,
                "voice": sarvam_speaker, "boundaries": boundaries,
                "tts_requests": 0, "cache_hit": True, "narration_segments": 1,
            }
            if stats is not None:
                stats.update({
                    "tts_requests": 0, "cache_hit": True,
                    "tts_engine": "sarvam", "tts_model": sarvam_model,
                })
            return _log_voice_runtime(result, config, stats=stats)

    # Cache lookup follows the exact generation order so model/voice never change.
    for model in GEMINI_TTS_MODELS:
        for voice in GEMINI_VOICES:
            hit = cache.get_voice(narration_hash(model, voice, script))
            if hit is None:
                continue
            cached_path, meta = hit
            shutil.copy2(cached_path, destination)
            boundaries = list(meta.get("boundaries") or [])
            log.info(
                "V2 voice cache hit: %s/%s, %.1f KB, %s boundaries (tts_requests=0)",
                model, voice, destination.stat().st_size / 1024, len(boundaries),
            )
            result = {
                "path": destination, "engine": "gemini", "model": model,
                "voice": voice, "boundaries": boundaries,
                "tts_requests": 0, "cache_hit": True, "narration_segments": 1,
            }
            if stats is not None:
                stats.update({"tts_requests": 0, "cache_hit": True, "tts_engine": "gemini", "tts_model": model})
            return _log_voice_runtime(result, config, stats=stats)

    if sarvam_key:
        try:
            tts_requests += 1
            info = _sarvam_tts(script, destination, config)
            cache.put_voice(
                narration_hash(sarvam_model, sarvam_speaker, script), destination,
                model=sarvam_model, voice=sarvam_speaker, boundaries=[],
            )
            log.info(
                "V2 voice: sarvam %s/%s, %.1f KB, tts_requests=%s (1 continuous narration)",
                sarvam_model, sarvam_speaker, destination.stat().st_size / 1024,
                tts_requests,
            )
            result = {
                "path": destination, "engine": info["engine"], "model": info["model"],
                "voice": info["voice"], "boundaries": [],
                "tts_requests": tts_requests, "cache_hit": False,
                "narration_segments": 1,
            }
            if stats is not None:
                stats.update({
                    "tts_requests": tts_requests, "cache_hit": False,
                    "tts_engine": "sarvam", "tts_model": sarvam_model,
                })
            return _log_voice_runtime(result, config, stats=stats)
        except Exception as exc:
            errors.append(f"sarvam/{sarvam_model}: {exc}")
            log.warning("V2 Sarvam primary TTS failed (%s) — trying Gemini", exc)

    if key:
        timeout = max(45, int(getattr(config, "llm_timeout", 90) or 90))
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        for model in GEMINI_TTS_MODELS:
            for voice in GEMINI_VOICES:
                try:
                    tts_requests += 1
                    response = requests.post(
                        GEMINI_INTERACTIONS_URL,
                        headers=headers,
                        json=_interaction_payload(script, model, voice),
                        timeout=timeout,
                    )
                except requests.RequestException as exc:
                    errors.append(f"{model}/{voice}: {exc!r}")
                    continue
                if response.status_code >= 400:
                    errors.append(f"{model}/{voice}: HTTP {response.status_code}")
                    # A quota/model failure is terminal for that model.
                    if response.status_code in (400, 401, 403, 404, 429):
                        break
                    continue
                try:
                    body = response.json()
                except ValueError:
                    errors.append(f"{model}/{voice}: non-JSON response")
                    continue
                audio = _extract_interaction_audio(body)
                if audio is None:
                    errors.append(f"{model}/{voice}: no audio in response")
                    continue
                _write_audio_bytes(audio, destination, config)
                boundaries = _extract_interaction_boundaries(body)
                cache.put_voice(
                    narration_hash(model, voice, script), destination,
                    model=model, voice=voice, boundaries=boundaries,
                )
                log.info(
                    "V2 voice: %s/%s, %.1f KB, %s boundaries, tts_requests=%s (1 continuous narration)",
                    model, voice, destination.stat().st_size / 1024, len(boundaries), tts_requests,
                )
                if tts_requests != 1:
                    log.warning("V2 TTS used %s requests for one Short (expected 1)", tts_requests)
                result = {
                    "path": destination, "engine": "gemini", "model": model,
                    "voice": voice, "boundaries": boundaries,
                    "tts_requests": tts_requests, "cache_hit": False,
                    "narration_segments": 1,
                }
                if stats is not None:
                    stats.update({"tts_requests": tts_requests, "cache_hit": False, "tts_engine": "gemini", "tts_model": model})
                return _log_voice_runtime(result, config, stats=stats)
    else:
        errors.append("GEMINI_API_KEY is not configured")

    edge_key = narration_hash("edge-tts", EDGE_VOICE, script)
    edge_hit = cache.get_voice(edge_key)
    if edge_hit is not None:
        cached_path, meta = edge_hit
        shutil.copy2(cached_path, destination)
        boundaries = list(meta.get("boundaries") or [])
        log.info("V2 voice cache hit: edge-tts %s (tts_requests=0)", EDGE_VOICE)
        result = {
            "path": destination, "engine": "edge-tts", "model": EDGE_VOICE,
            "boundaries": boundaries, "edge_boundary_error": "",
            "tts_requests": 0, "cache_hit": True, "narration_segments": 1,
        }
        if stats is not None:
            stats.update({"tts_requests": 0, "cache_hit": True, "tts_engine": "edge-tts", "tts_model": EDGE_VOICE})
        return _log_voice_runtime(result, config, stats=stats)

    log.warning(
        "Primary/fallback TTS failed (%s) — falling back to %s",
        "; ".join(errors)[:300], EDGE_VOICE,
    )
    result = _edge_fallback(script, destination, config)
    tts_requests += 1
    cache.put_voice(
        edge_key, destination, model="edge-tts", voice=EDGE_VOICE,
        boundaries=result.get("boundaries") or [],
    )
    result["tts_requests"] = tts_requests
    result["cache_hit"] = False
    result["narration_segments"] = 1
    if stats is not None:
        stats.update({"tts_requests": tts_requests, "cache_hit": False, "tts_engine": "edge-tts", "tts_model": EDGE_VOICE})
    return _log_voice_runtime(result, config, stats=stats)


def _norm_word(value: Any) -> str:
    """Normalize ASR/Hindi tokens without changing the displayed spelling."""
    text = unicodedata.normalize("NFC", str(value or "")).lower().replace("?", "")
    text = _PUNCT.sub("", text).strip()
    aliases = {
        "isro": "????", "apple": "?????", "satellite": "????????",
        "0": "?", "1": "?", "2": "?", "3": "?", "4": "?",
        "5": "?", "6": "?", "7": "?", "8": "?", "9": "?",
    }
    return aliases.get(text, text)


def _token_weight(token: str) -> int:
    cleaned = re.sub(r"[\s\W_]+", "", str(token or ""), flags=re.UNICODE)
    return max(1, len(cleaned))


def _speech_span(words: list[dict], total: float) -> tuple[float, float]:
    starts = [float(w.get("start") or 0.0) for w in words if float(w.get("end") or 0.0) > float(w.get("start") or 0.0)]
    ends = [float(w.get("end") or 0.0) for w in words if float(w.get("end") or 0.0) > float(w.get("start") or 0.0)]
    if starts and ends:
        start = max(0.0, min(starts))
        end = min(max(total, 0.1), max(ends))
        if end > start:
            return start, end
    return 0.0, max(0.1, float(total or 0.1))

def _segment_words(body: dict[str, Any]) -> list[dict]:
    """Build pseudo-word timings from real Whisper segment boundaries."""
    words: list[dict] = []
    for seg in body.get("segments") or []:
        if not isinstance(seg, dict):
            continue
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        start = float(seg.get("start") or 0.0)
        end = float(seg.get("end") or start)
        if end <= start:
            end = start + 0.2
        parts = [p for p in text.split() if p.strip()]
        if not parts:
            continue
        step = (end - start) / max(1, len(parts))
        for i, part in enumerate(parts):
            s = start + i * step
            e = start + (i + 1) * step if i < len(parts) - 1 else end
            words.append({"word": part, "start": round(s, 3), "end": round(max(s + 0.02, e), 3)})
    return words


def _groq_words(audio_path: Path, config: Config) -> tuple[list[dict], str, str]:
    """Ask Groq Whisper for word timestamps; fall back to segment-interpolated words.

    Returns (words, mode, error). Never raises; caller gets exact error text.
    """
    key = _groq_key(config)
    if not key:
        return [], "groq_unavailable", "GROQ_API_KEY is not configured"
    if not audio_path.exists() or audio_path.stat().st_size <= 0:
        return [], "groq_unavailable", f"audio missing/empty: {audio_path.name}"

    try:
        upload_path, mime = _normalize_for_whisper(audio_path, config)
    except Exception as exc:
        return [], "groq_unavailable", f"audio normalization failed: {exc.__class__.__name__}: {exc}"

    timeout = max(60, int(getattr(config, "llm_timeout", 120) or 120))
    last_error = "Groq Whisper unavailable"
    try:
        for attempt in range(3):
            try:
                with upload_path.open("rb") as handle:
                    files = {
                        "file": (upload_path.name, handle, mime),
                        "model": (None, GROQ_WHISPER_MODEL),
                        "language": (None, "hi"),
                        "response_format": (None, "verbose_json"),
                        "timestamp_granularities[]": (None, "word"),
                    }
                    response = requests.post(
                        GROQ_TRANSCRIPTION_URL,
                        headers={"Authorization": f"Bearer {key}"},
                        files=files,
                        timeout=timeout,
                    )
            except requests.RequestException as exc:
                last_error = f"transport {exc.__class__.__name__}: {exc}"
                log.warning("Groq Whisper transport failure (attempt %s/3): %s", attempt + 1, last_error)
                if attempt < 2:
                    time.sleep(_retry_delay(None, attempt))
                    continue
                return [], "groq_unavailable", last_error

            body_text = (response.text or "")[:500]
            if response.status_code in (429, 503) and attempt < 2:
                last_error = f"HTTP {response.status_code}: {body_text}"
                log.warning("Groq Whisper retryable HTTP %s (attempt %s/3): %s", response.status_code, attempt + 1, body_text)
                time.sleep(_retry_delay(response, attempt))
                continue
            if response.status_code >= 400:
                last_error = f"HTTP {response.status_code}: {body_text}"
                log.warning("Groq Whisper failed: %s", last_error)
                return [], "groq_unavailable", last_error

            try:
                body = response.json()
            except ValueError as exc:
                last_error = f"invalid JSON: {exc.__class__.__name__}: {body_text}"
                log.warning("Groq Whisper invalid JSON: %s", last_error)
                return [], "groq_unavailable", last_error

            words: list[dict] = []
            for item in body.get("words") or []:
                if not isinstance(item, dict):
                    continue
                word = str(item.get("word") or "").strip()
                if not word:
                    continue
                words.append({
                    "word": word,
                    "start": round(float(item.get("start") or 0.0), 3),
                    "end": round(float(item.get("end") or 0.0), 3),
                })
            if words:
                log.info("Groq Whisper words: %s (upload=%s bytes)", len(words), upload_path.stat().st_size)
                return words, "groq_words", ""

            seg_words = _segment_words(body if isinstance(body, dict) else {})
            if seg_words:
                log.warning("Groq Whisper returned no word timings; using %s segment-interpolated timings", len(seg_words))
                return seg_words, "groq_segments", ""

            last_error = f"no words/segments in response: {body_text}"
            log.warning("Groq Whisper unusable response: %s", last_error)
            return [], "groq_unavailable", last_error
    finally:
        try:
            upload_path.unlink(missing_ok=True)
        except Exception:
            pass
    return [], "groq_unavailable", last_error


def _clamp_word_timings(words: list[dict], total: float) -> list[dict]:
    """Enforce monotonic, non-overlapping, positive-length word timings."""
    limit = max(0.1, float(total or 0.1))
    result: list[dict] = []
    prev = 0.0
    for item in words:
        token = str(item.get("word") or "").strip()
        if not token:
            continue
        start = min(max(float(item.get("start") or 0.0), 0.0, prev), max(0.0, limit - 0.02))
        end = float(item.get("end") or (start + 0.08))
        end = min(max(end, start + 0.02), limit)
        if end <= start:
            end = min(limit, start + 0.02)
            if end <= start:
                start = max(0.0, end - 0.02)
        result.append({"word": token, "start": round(start, 3), "end": round(end, 3)})
        prev = result[-1]["end"]
    return result


def _repair_collapsed_timings(
    words: list[dict], total: float, raw: list[dict] | None = None,
) -> list[dict]:
    """Redistribute collapsed/overlapping ASR timings proportionally when degenerate.

    Whisper occasionally returns many zero-length or overlapping word spans.
    `_project_words` / `_clamp_word_timings` then serialize those into a dense
    pile-up; detecting density as well as raw collapse lets us recover a real
    speech span from the ASR source (or the full audio) before rendering.
    """
    if not words or total <= 0:
        return words
    collapsed = sum(1 for w in words if float(w.get("end") or 0) - float(w.get("start") or 0) < 0.02)
    overlaps = sum(
        1 for a, b in zip(words, words[1:])
        if float(b.get("start") or 0) < float(a.get("end") or 0) - 0.03
    )
    starts = [float(w.get("start") or 0.0) for w in words]
    ends = [float(w.get("end") or 0.0) for w in words]
    span = max(ends) - min(starts) if starts and ends else 0.0
    density = len(words) / max(0.1, span)
    piled_up = len(words) >= 8 and density > 12.0 and span < float(total) * 0.7
    if max(collapsed, overlaps) < max(2, len(words) // 4) and not piled_up:
        return words
    span_start, span_end = _speech_span(raw or [], float(total))
    if raw and (span_end - span_start) >= 0.5 and len(raw) / (span_end - span_start) <= 12.0:
        pass
    else:
        span_start, span_end = 0.0, float(total)
    tokens = [str(w.get("word") or "") for w in words]
    repaired = _proportional_words(tokens, span_start, span_end, float(total))
    log.warning(
        "V2 alignment repaired collapsed timings: collapsed=%s overlaps=%s density=%.1f/s "
        "words=%s span=%.3f-%.3f",
        collapsed, overlaps, density, len(words), span_start, span_end,
    )
    return repaired


def _proportional_words(tokens: list[str], start: float, end: float, total: float) -> list[dict]:
    start = max(0.0, min(float(start), max(0.0, float(total))))
    end = max(start + 0.1, min(float(end), max(start + 0.1, float(total))))
    weights = [_token_weight(t) for t in tokens]
    span = max(0.1, end - start)
    cursor = start
    words: list[dict] = []
    denom = float(sum(weights) or len(tokens) or 1)
    for index, (token, weight) in enumerate(zip(tokens, weights)):
        nxt = end if index == len(tokens) - 1 else min(end, cursor + span * (weight / denom))
        words.append({"word": token, "start": round(cursor, 3), "end": round(max(cursor + 0.02, nxt), 3)})
        cursor = max(cursor + 0.02, nxt)
    return _clamp_word_timings(words, total)


def _project_words(
    tokens: list[str], timed: list[dict], *, total_duration: float | None = None, min_ratio: float = 0.35
) -> list[dict] | None:
    """Project real timings onto exact script tokens, preserving spelling.

    Uses SequenceMatcher anchors and linearly interpolates unmatched gaps between
    nearest real anchors. Never splits conjuncts (tokens come from script split()).
    """
    pool = [
        (_norm_word(item.get("word")), float(item.get("start") or 0.0), float(item.get("end") or 0.0))
        for item in timed or []
        if _norm_word(item.get("word"))
    ]
    if not pool or not tokens:
        return None

    norm_tokens = [_norm_word(t) or t.lower() for t in tokens]
    pool_norm = [p[0] for p in pool]
    matcher = SequenceMatcher(None, norm_tokens, pool_norm, autojunk=False)
    anchors: list[tuple[int, int, int]] = []  # token_index, pool_index, size
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(min(i2 - i1, j2 - j1)):
                anchors.append((i1 + offset, j1 + offset, 1))
    matched = len(anchors)
    ratio = matched / max(1, len(tokens))
    if matched < max(3, math.ceil(len(tokens) * min_ratio)):
        return None

    assigned: list[dict | None] = [None] * len(tokens)
    for ti, pi, _ in anchors:
        start, end = pool[pi][1], pool[pi][2]
        assigned[ti] = {"word": tokens[ti], "start": round(start, 3), "end": round(max(start + 0.02, end), 3)}

    # Interpolate contiguous unmatched gaps between anchor boundaries.
    anchor_positions = [-1] + [i for i, v in enumerate(assigned) if v is not None] + [len(assigned)]
    for left_pos, right_pos in zip(anchor_positions, anchor_positions[1:]):
        lo, hi = left_pos + 1, right_pos
        if lo >= hi:
            continue
        left = assigned[left_pos] if left_pos >= 0 else None
        right = assigned[right_pos] if right_pos < len(assigned) else None
        gap_start = float(left["end"]) if left else max(0.0, pool[anchors[0][1]][1] - 0.25)
        gap_end = float(right["start"]) if right else min(float(total_duration or pool[anchors[-1][1]][2] + 0.4), float(pool[anchors[-1][1]][2]) + 0.4)
        if gap_end <= gap_start:
            gap_end = gap_start + 0.06 * (hi - lo)
        seg = _proportional_words(tokens[lo:hi], gap_start, gap_end, float(total_duration or gap_end))
        for offset, word in enumerate(seg):
            assigned[lo + offset] = word

    result = [w for w in assigned if w is not None]
    if len(result) != len(tokens):
        return None
    # Ensure exact script spelling and monotonic order.
    repaired = []
    prev = 0.0
    for token, item in zip(tokens, result):
        start = max(prev, float(item["start"]))
        end = max(start + 0.02, float(item["end"]))
        repaired.append({"word": token, "start": round(start, 3), "end": round(end, 3)})
        prev = end
    if total_duration:
        repaired = _clamp_word_timings(repaired, float(total_duration))
    return repaired


def _has_real_timings(words: list[dict]) -> bool:
    if not words:
        return False
    usable = sum(
        1 for word in words
        if float(word.get("end") or 0) > float(word.get("start") or 0) >= 0
    )
    return usable >= max(1, len(words) // 2)


def align_words_v2_detailed(
    audio_path: Path,
    script: str,
    config: Config = CFG,
    boundaries: list[dict] | None = None,
) -> tuple[list[dict], str]:
    """Align word timings to the exact approved Devanagari script.

    Never crashes a valid voiceover: uses a 3-tier cascade and records mode.
    """
    tokens = str(script or "").split()
    if not tokens:
        raise RuntimeError("Cannot align an empty script")

    vo_duration = probe_duration(audio_path, config)
    whisper_words, whisper_mode, whisper_error = _groq_words(audio_path, config)
    edge_words = [item for item in (boundaries or []) if isinstance(item, dict)]
    log.info(
        "V2 alignment diagnostics: script_words=%s whisper_words=%s edge_words=%s vo_dur=%.3f script_head=%s whisper_head=%s",
        len(tokens), len(whisper_words), len(edge_words), vo_duration,
        [_norm_word(t) for t in tokens[:8]],
        [_norm_word(w.get('word')) for w in whisper_words[:8]],
    )

    # Tier 1: anchor/interpolate against real Whisper timings.
    if whisper_words:
        words = _project_words(tokens, whisper_words, total_duration=vo_duration, min_ratio=0.25)
        if words and _has_real_timings(words):
            words = _clamp_word_timings(
                _repair_collapsed_timings(words, vo_duration or words[-1]["end"], raw=whisper_words),
                vo_duration or words[-1]["end"],
            )
            log.info("V2 alignment mode=groq_words_aligned words=%s", len(words))
            return words, "groq_words_aligned"

    # Tier 2: proportional across real Whisper speech span.
    if whisper_words and _has_real_timings(whisper_words):
        span_start, span_end = _speech_span(whisper_words, vo_duration)
        words = _proportional_words(tokens, span_start, span_end, vo_duration or span_end)
        if words and _has_real_timings(words):
            log.warning("V2 alignment mode=groq_span_proportional (whisper anchor match too low: %s)", whisper_error or whisper_mode)
            return words, "groq_span_proportional"

    # Tier 3a: Edge boundaries projected.
    if edge_words:
        projected = _project_words(tokens, edge_words, total_duration=vo_duration, min_ratio=0.25)
        if projected and _has_real_timings(projected):
            projected = _clamp_word_timings(
                _repair_collapsed_timings(projected, vo_duration or projected[-1]["end"], raw=edge_words),
                vo_duration or projected[-1]["end"],
            )
            log.warning("V2 alignment mode=edge_words (Groq unavailable/low-match: %s)", whisper_error or whisper_mode)
            return projected, "edge_words"
        if _has_real_timings(edge_words):
            span_start, span_end = _speech_span(edge_words, vo_duration)
            words = _proportional_words(tokens, span_start, span_end, vo_duration or span_end)
            log.warning("V2 alignment mode=edge_span_proportional")
            return words, "edge_span_proportional"

    # Tier 3b: duration proportional fallback (never crash).
    total = vo_duration
    if total <= 0:
        total = max(6.0, len(tokens) * 0.35)
    words = _proportional_words(tokens, 0.0, total, total)
    log.warning(
        "V2 alignment mode=duration_proportional (no usable ASR timings). groq=%s edge_words=%s",
        whisper_error or whisper_mode, len(edge_words),
    )
    return words, "duration_proportional"


def align_words_v2(
    audio_path: Path,
    script: str,
    config: Config = CFG,
    boundaries: list[dict] | None = None,
) -> list[dict]:
    words, _mode = align_words_v2_detailed(audio_path, script, config=config, boundaries=boundaries)
    return words


def _event_amplitude(kind: str, position: float, length: float) -> float:
    """Deterministic pseudo-noise in [-1, 1] for procedural SFX."""
    value = math.sin(position * 12.9898 + length * 78.233 + ord(kind[0]) * 3.7)
    return (value * 43758.5453) % 1.0 * 2.0 - 1.0


def _event_samples(kind: str, seconds: float) -> list[float]:
    """Render one sparse, story-aware sound effect (no whoosh on every cut)."""
    count = max(1, int(seconds * SAMPLE_RATE))
    out: list[float] = []
    for index in range(count):
        t = index / float(SAMPLE_RATE)
        if kind == "hook":  # subtle low boom + airy whoosh at t=0.0s (never masks speech)
            whoosh = _event_amplitude("hook", index, seconds) * min(1.0, t / 0.03)
            value = 0.48 * math.sin(2 * math.pi * 54 * t) * math.exp(-8.0 * t)
            value += 0.16 * math.sin(2 * math.pi * 82 * t) * math.exp(-11.0 * t)
            value += 0.10 * whoosh * math.exp(-9.0 * t)
        elif kind == "clue":  # one soft reverse whoosh when a clue surfaces
            envelope = min(1.0, t / max(0.01, seconds)) ** 2
            noise = _event_amplitude("clue", index, seconds)
            value = 0.55 * noise * envelope * math.exp(-1.5 * (1.0 - t / seconds))
        elif kind == "problem":  # restrained pulse, two soft thumps
            value = 0.0
            for offset in (0.0, 0.19):
                if t >= offset:
                    local = t - offset
                    value += 0.7 * math.sin(2 * math.pi * 61 * local) * math.exp(-13 * local)
        elif kind == "reveal":  # short riser immediately before the reveal
            sweep = 180.0 + 520.0 * (t / max(0.01, seconds))
            value = 0.45 * math.sin(2 * math.pi * sweep * t) * (t / max(0.01, seconds))
        else:  # clean chime/impact on payoff
            value = 0.0
            for frequency, weight in ((523.25, 1.0), (659.25, 0.45), (783.99, 0.28)):
                value += weight * math.sin(2 * math.pi * frequency * t) * math.exp(-6.5 * t)
        out.append(max(-1.0, min(1.0, value)))
    return out


_CUE_ALIASES = {
    "boom": "hook", "whoosh": "clue", "pulse": "problem", "riser": "reveal", "chime": "payoff",
    "hook": "hook", "open": "hook", "opening": "hook",
    "clue": "clue", "evidence": "clue", "discovery": "clue",
    "problem": "problem", "conflict": "problem", "tension": "problem",
    "reveal": "reveal", "twist": "reveal", "turn": "reveal",
    "payoff": "payoff", "end": "payoff", "resolution": "payoff",
}
_CUE_LENGTHS = {
    "hook": 0.45, "clue": 0.28, "problem": 0.70,
    "reveal": 0.60, "payoff": 0.85,
}


def _cue_events(cues: list[dict], words: list[dict], total: float) -> list[tuple[str, float]]:
    """Map cue dictionaries to at most five sparse timed SFX events."""
    if not words:
        return []
    anchors = {
        "hook": 0.0,  # cold-open impact lands exactly at t=0.0s
        "clue": float(words[max(0, len(words) // 4)].get("start") or 0.0),
        "problem": float(words[max(0, len(words) // 2)].get("start") or 0.0),
        "reveal": float(words[max(0, (3 * len(words)) // 4)].get("start") or 0.0),
        "payoff": float(words[-1].get("start") or 0.0),
    }
    if cues:
        events: list[tuple[str, float]] = []
        for cue in cues:
            if not isinstance(cue, dict):
                continue
            raw = str(cue.get("kind") or cue.get("type") or cue.get("cue") or "").lower()
            kind = next((canon for key, canon in _CUE_ALIASES.items() if key in raw), "")
            if not kind:
                continue
            time_value = cue.get("time", cue.get("start", cue.get("at")))
            try:
                at = float(time_value) if time_value is not None else anchors[kind]
            except (TypeError, ValueError):
                at = anchors[kind]
            if kind == "hook" and time_value is None:
                at = 0.0
            events.append((kind, max(0.0, min(total - 0.2, at))))
        # No repeated whoosh on every cut: keep one event per cue kind.
        seen: set[str] = set()
        return [event for event in events if not (event[0] in seen or seen.add(event[0]))][:5]
    return [(kind, anchors[kind]) for kind in ("hook", "clue", "problem", "reveal", "payoff")]


def _write_stems(
    workdir: Path, total: float, words: list[dict], cues: list[dict]
) -> tuple[Path, Path]:
    """Write bounded-memory ambient music and sparse SFX WAV stems."""
    workdir.mkdir(parents=True, exist_ok=True)
    music_path = workdir / "music.wav"
    fx_path = workdir / "fx.wav"
    frames = int(total * SAMPLE_RATE)
    fx = array("h", [0]) * frames
    for kind, at in _cue_events(cues, words, total):
        samples = _event_samples(kind, _CUE_LENGTHS[kind])
        offset = int(at * SAMPLE_RATE)
        for position, value in enumerate(samples):
            index = offset + position
            if index >= frames:
                break
            fx[index] = int(max(-32768, min(32767, fx[index] + value * 18000)))

    chunk = 4096
    with wave.open(str(music_path), "wb") as music, wave.open(str(fx_path), "wb") as sfx:
        music.setnchannels(1)
        music.setsampwidth(2)
        music.setframerate(SAMPLE_RATE)
        sfx.setnchannels(1)
        sfx.setsampwidth(2)
        sfx.setframerate(SAMPLE_RATE)
        for start in range(0, frames, chunk):
            stop = min(start + chunk, frames)
            bed = array("h")
            for index in range(start, stop):
                t = index / float(SAMPLE_RATE)
                # Subtle fade-out on music bed only (never on voice stem).
                fade_out = min(1.0, max(0.0, (total - t) / 0.35))
                fade_in = min(1.0, t / 0.8)
                fade = min(fade_in, fade_out)
                tremolo = 0.72 + 0.28 * math.sin(2 * math.pi * 0.07 * t)
                value = (
                    0.30 * math.sin(2 * math.pi * 110.0 * t)
                    + 0.18 * math.sin(2 * math.pi * 164.81 * t)
                    + 0.10 * math.sin(2 * math.pi * 220.0 * t)
                )
                bed.append(int(max(-32768, min(32767, value * tremolo * fade * 15000))))
            music.writeframes(bed.tobytes())
            sfx.writeframes(fx[start:stop].tobytes())
    return music_path, fx_path


TRAILING_PAD_SECONDS = 0.06


def _prepare_padded_voice(
    vo_path: Path, workdir: Path, config: Config, words: list[dict] | None = None,
) -> tuple[Path, float]:
    """Trim leading silence (>60ms), hit voice at 0.05s, tight-trim the tail.

    Zero-silence cold open: long leading TTS dead air is removed so speech lands
    50ms after t=0.0s. Only the two ends are trimmed (never internal pauses),
    and a 60ms clean tail prevents the final syllable from clipping without
    leaving the old ~450ms dead-air loop gap.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    padded = workdir / "vo.wav"
    leading = workdir / "vo_leading.wav"
    raw_duration = probe_duration(vo_path, config)
    # Drop leading dead air (any silence >60ms at -60dB) and reinsert a clean
    # 50ms pre-roll so the first syllable always hits at exactly 0.05s.
    trim_start = "silenceremove=start_periods=1:start_duration=0:start_threshold=-60dB:start_silence=0"
    trim_tail = "silenceremove=start_periods=1:start_duration=0:start_threshold=-45dB:start_silence=0"
    run_command([
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(vo_path), "-af", f"{trim_start},adelay=50:all=1",
        "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(leading),
    ], cwd=workdir, timeout=120)
    leading_duration = probe_duration(leading, config)
    leading_removed = max(0.0, raw_duration - leading_duration)
    command = [
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(leading),
        "-af",
        (
            # Trim ONLY the two ends: a positive end-period setting would end
            # audio at the first internal silence and cut narration mid-clip.
            # Reverse, tight-trim the old tail (-45dB), reverse back, then pad.
            f"areverse,{trim_tail},areverse,apad=pad_dur={TRAILING_PAD_SECONDS:.3f}"
        ),
        "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le",
        str(padded),
    ]
    run_command(command, cwd=workdir, timeout=120)
    if not padded.exists() or padded.stat().st_size < 1000:
        raise RuntimeError("V2 padded voice is missing or empty")
    dur = probe_duration(padded, config)
    if dur <= 0:
        raise RuntimeError("V2 padded voice duration is unreadable")
    # Alignment was measured before trimming. Keep captions and scene cuts on
    # the same timeline as the trimmed voice; internal pauses stay untouched.
    for word in words or []:
        for key in ("start", "end"):
            word[key] = max(0.0, float(word[key]) - leading_removed)
    leading.unlink(missing_ok=True)
    log.info(
        "V2 VO ffprobe: raw_duration=%.6f vo_duration=%.6f leading_removed=%.6f "
        "voice_offset=0.05 trailing_pad=%.3f",
        raw_duration, dur, leading_removed, TRAILING_PAD_SECONDS,
    )
    return padded, dur


def build_audio_mix(
    vo_path: Path,
    words: list[dict],
    cues: list[dict],
    workdir: Path,
    config: Config = CFG,
) -> Path:
    """Mix dry VO, ducked ambient bed and sparse SFX into ``audio_mix.wav``."""
    workdir.mkdir(parents=True, exist_ok=True)
    padded_vo, vo_duration = _prepare_padded_voice(vo_path, workdir, config, words)
    total = vo_duration
    music_path, fx_path = _write_stems(workdir, total, words or [], cues or [])
    destination = workdir / "audio_mix.wav"

    voice_filter = (
        "[0:a]highpass=f=80,"
        "equalizer=f=260:t=q:w=1:g=-2,"
        "equalizer=f=3200:t=q:w=1:g=2,"
        "acompressor=threshold=0.10:ratio=3:attack=8:release=100:makeup=1.6,"
        "aresample=48000,asplit=2[vo][sidechain]"
    )
    bed_filter = f"[1:a]volume=-14dB,aresample=48000[bed]"
    fx_filter = f"[2:a]volume=-8dB,aresample=48000[sfx]"
    duck_filter = (
        "[bed][sidechain]sidechaincompress=threshold=0.03:ratio=6:attack=12:release=240[ducked]"
    )
    mix_filter = (
        "[vo][ducked][sfx]amix=inputs=3:duration=first:normalize=0,"
        "dynaudnorm=f=150:g=11:p=0.90,"
        "alimiter=limit=0.84:level=disabled:latency=1,"
        "aresample=48000[aout]"
    )
    command = [
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1",
        "-i", str(padded_vo), "-i", str(music_path), "-i", str(fx_path),
        "-filter_complex", ";".join(
            (voice_filter, bed_filter, fx_filter, duck_filter, mix_filter)
        ),
        "-map", "[aout]", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1",
        str(destination),
    ]
    run_command(command, cwd=workdir, timeout=300)
    for stem in (music_path, fx_path):
        try:
            stem.unlink(missing_ok=True)
        except Exception:
            pass
    if not destination.exists() or destination.stat().st_size < 10_000:
        raise RuntimeError("FFmpeg did not produce a usable V2 audio mix")
    log.info("V2 audio mix ready: %.2fs (padded_vo=%.2fs), %.1f KB", total, vo_duration, destination.stat().st_size / 1024)
    return destination


__all__ = [
    "GEMINI_TTS_MODELS", "GROQ_WHISPER_MODEL", "VOICE_STYLE",
    "synthesize_v2_voice", "align_words_v2", "align_words_v2_detailed", "build_audio_mix",
]

"""V2 sequential renderer: 720x1280 beats, burned ASS captions, mixed audio.

No browser is involved. Each scene's single plate is copied into a temporary
workspace, rendered into two motion beats, then removed before the next scene
is opened, so peak memory stays bounded on 512 MB tiers.
"""

from __future__ import annotations

import gc
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

try:
    import resource  # type: ignore
except Exception:  # Windows
    resource = None  # type: ignore


from config import CFG, Config
from media import probe_duration
from utils import run_command

log = logging.getLogger("klipr.v2_renderer")


def rss_mb() -> float | None:
    """Best-effort process RSS in MB (/proc on Linux, psutil/tasklist fallback)."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    try:
        import psutil  # type: ignore

        return round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 1)
    except Exception:
        return None


def _child_ru_maxrss_mb() -> float | None:
    """Peak RSS of child processes (Linux reports KB; Windows is unsupported/null)."""
    if resource is None or os.name == "nt":
        return None
    try:
        value = int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
    except Exception:
        return None
    if value <= 0:
        return 0.0
    # Linux ru_maxrss is KB.
    return round(value / 1024.0, 1)


_PERSISTED_CHECKPOINT_STAGES = frozenset({
    "evidence_gate_pass", "voiceover", "final_mux", "duration_verified", "upload",
})


def _should_persist_checkpoint(stage: str) -> bool:
    """Only persist key/failure checkpoints; log every checkpoint locally."""
    if re.fullmatch(r"plate_[1-6]", str(stage or "")):
        return True
    name = str(stage or "")
    return name in _PERSISTED_CHECKPOINT_STAGES or "fail" in name or "error" in name


def checkpoint(stage: str, **fields: Any) -> dict[str, Any]:
    payload = {
        "stage": stage,
        "rss_mb": rss_mb(),
        "child_ru_maxrss_mb": _child_ru_maxrss_mb(),
        "ts": round(time.time(), 3),
        **fields,
    }
    msg = "V2_RSS " + " ".join(f"{k}={v}" for k, v in payload.items())
    log.info(msg)
    print(msg, flush=True)
    # Best-effort persistence for post-restart diagnosis (Render may lose logs).
    # Skip redundant *_start/*_loaded/beat_* rows to keep controller_logs lean.
    if _should_persist_checkpoint(stage):
        try:
            from db import Database
            Database().client.table("controller_logs").insert({
                "draft_id": None,
                "passed": False,
                "quality_score": 0,
                "checks": {"v2_rss_checkpoint": payload},
                "reason": msg[:500],
            }).execute()
        except Exception:
            pass
    return payload

WIDTH = 720
HEIGHT = 1280
FPS = 24
SCENES = 6
BEATS_PER_SCENE = 2

_FONT = "Noto Sans Devanagari Bold"
_SIZE = 58
_WHITE = "&H00FFFFFF&"
_GOLD = "&H0052D5FF&"  # ASS uses BGR: #FFD552
_BLACK = "&H00000000&"
_POSITION = r"{\pos(330,800)}"
_BADGE_STYLE_NAME = "HookBadge"
_BADGE_STYLE = (
    f"Style: {_BADGE_STYLE_NAME},{_FONT},46,{_WHITE},{_WHITE},{_BLACK},"
    "&H58000000&,-1,0,0,0,100,100,0,0,3,10,0,5,0,60,60,1"
)
_BADGE_POSITION = r"{\an5\pos(360,430)\fad(60,240)}"
_BADGE_START = 0.0
_BADGE_END = 1.8
_NUMBER_STYLE_NAME = "NumberPlate"
_NUMBER_STYLE = (
    f"Style: {_NUMBER_STYLE_NAME},{_FONT},74,{_GOLD},{_GOLD},{_BLACK},"
    "&H70000000&,-1,0,0,0,100,100,0,0,3,12,0,5,0,60,60,1"
)
_NUMBER_POSITION = (r"{\an5\pos(360,560)\fscx80\fscy80"
                    r"\t(0,220,\fscx100\fscy100)\fad(60,240)}")
_NUMBER_START = 0.05
FIRST_BEAT_MAX_SECONDS = 1.6
FIRST_BEAT_MIN_SECONDS = 1.2

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".ppm", ".tif", ".tiff"}


def beat_durations(
    boundaries: list[float],
    first_beat_max: float = FIRST_BEAT_MAX_SECONDS,
    first_beat_min: float = FIRST_BEAT_MIN_SECONDS,
) -> list[float]:
    """Split 6 scene boundaries into 12 beats; cap Beat 1 at 1.2–1.6s.

    Scene 0 is split asymmetrically so the visual state changes before the
    2-second swipe point without adding plates or changing total duration.
    """
    spans = [max(0.0, b - a) for a, b in zip(boundaries, boundaries[1:])]
    if len(spans) != SCENES:
        raise ValueError("beat_durations requires 6 scene spans (7 boundaries)")
    durations: list[float] = []
    for scene, span in enumerate(spans):
        if scene == 0:
            first = min(first_beat_max, max(first_beat_min, span * 0.4))
            first = max(0.0, min(first, span * 0.65))
        else:
            first = span / BEATS_PER_SCENE
        durations.extend([first, span - first])
    return durations


def _clean_hook_headline(raw: Any) -> str:
    """Keep a safe 3–5 word Devanagari Frame 0 badge (no ASS override chars)."""
    text = re.sub(r"[{}\\\r\n]", " ", str(raw or ""))
    tokens = [tok for tok in re.findall(r"[\u0900-\u097F]+|\d+", text) if tok]
    if not (3 <= len(tokens) <= 5):
        return ""
    badge = " ".join(tokens)
    if len(badge) > 40:
        return ""
    return badge + ("!" if not badge.endswith(("!", "?")) else "")


def _append_hook_badge(path: Path, headline: str) -> None:
    """Add the upper-middle HookBadge style and 0.0–1.8s event to an ASS file."""
    badge = _clean_hook_headline(headline)
    if not badge:
        return
    content = path.read_text(encoding="utf-8")
    if _BADGE_STYLE not in content:
        content = content.replace("[Events]", _BADGE_STYLE + "\n\n[Events]", 1)
    event = (
        f"Dialogue: 1,{_timestamp(_BADGE_START)},{_timestamp(_BADGE_END)},"
        f"{_BADGE_STYLE_NAME},,0,0,0,,{_BADGE_POSITION}{badge}"
    )
    path.write_text(content.rstrip() + "\n" + event + "\n", encoding="utf-8")


def _clean_number_overlay(raw: Any) -> str:
    """Keep only safe digits / approved unit marks for a deterministic ASS plate."""
    text = str(raw or "").translate(
        str.maketrans("०१२३४५६७८९", "0123456789")
    )
    text = re.sub(r"[•|]", " · ", text)
    text = re.sub(r"[{}\\\r\n]", " ", text)
    text = re.sub(r"[^\d.,%xX×·\s\u0900-\u097F]", " ", text)
    # Preserve the existing ' · ' separator instead of splitting it into a
    # standalone token (which produced "104 · · · 2017"). Also heals legacy plates.
    parts = [" ".join(part.split()) for part in text.split("·")]
    tokens = [part for part in parts if part][:3]
    overlay = " · ".join(tokens)
    return overlay[:26].strip()


def _append_number_overlay(path: Path, overlay: str) -> None:
    """Add a deterministic animated ASS number plate for number/math Shorts."""
    clean = _clean_number_overlay(overlay)
    if not clean:
        return
    content = path.read_text(encoding="utf-8")
    if _NUMBER_STYLE_NAME not in content:
        content = content.replace("[Events]", _NUMBER_STYLE + "\n\n[Events]", 1)
    event = (
        f"Dialogue: 2,{_timestamp(_NUMBER_START)},{_timestamp(_BADGE_END)},"
        f"{_NUMBER_STYLE_NAME},,0,0,0,,{_NUMBER_POSITION}{clean}"
    )
    path.write_text(content.rstrip() + "\n" + event + "\n", encoding="utf-8")


def _timestamp(seconds: float) -> str:
    centiseconds = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(centiseconds, 360_000)
    minutes, remainder = divmod(remainder, 6_000)
    secs, cents = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cents:02d}"


def _chunks(words: list[dict], max_words: int = 3) -> list[list[dict]]:
    """Group balanced 2–3 whole tokens per caption chunk (no orphan flashes)."""
    chunks: list[list[dict]] = []
    current: list[dict] = []
    for item in words or []:
        if not isinstance(item, dict):
            continue
        token = " ".join(str(item.get("word") or "").split())
        if not token:
            continue
        clean = dict(item)
        clean["word"] = token
        current.append(clean)
        if len(current) >= max_words or (
            len(current) >= 2 and any(mark in token for mark in "।॥.!?")
        ):
            chunks.append(current)
            current = []
    if current:
        if len(current) == 1 and chunks:
            if len(chunks[-1]) < max_words:
                chunks[-1].extend(current)
            else:
                # Rebalance a 3+1 tail into 2+2 instead of flashing one word.
                tail = chunks[-1].pop()
                chunks.append([tail, current[0]])
        else:
            chunks.append(current)
    return [chunk for chunk in chunks if chunk]


def _karaoke_text(chunk: list[dict], active: int) -> str:
    """Mark every whole word with \\k; only the active word turns gold."""
    parts: list[str] = []
    for index, item in enumerate(chunk):
        start = float(item.get("start") or 0.0)
        end = float(item.get("end") or start + 0.25)
        centiseconds = max(3, int(round((end - start) * 100)))
        colour = _GOLD if index == active else _WHITE
        prefix = f"{{\\k{centiseconds}\\c{colour}\\2c{colour}}}"
        separator = r"\N" if index == 2 and len(chunk) > 2 else " "
        parts.append(prefix + str(item.get("word")) + separator)
    return "".join(parts).rstrip()


def build_ass(
    words: list[dict],
    destination: Path,
    config: Config = CFG,
    hook_headline: str = "",
    number_overlay: str = "",
) -> Path:
    """Write a Devanagari karaoke ASS track positioned at ``pos(330,886)``.

    Captions use balanced 2–3 words per chunk across at most two lines. The currently
    spoken word is highlighted in full with ASS ``\\k``, inactive words stay
    white, and there is a 4 px black outline for legibility over any plate.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = max(
        1.0,
        max((float(item.get("end") or 0) for item in words if isinstance(item, dict)),
            default=8.0) + 0.5,
    )
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{_FONT},{_SIZE},{_WHITE},{_GOLD},{_BLACK},&H80000000,-1,0,0,0,100,100,0,0,1,5,2,5,0,110,280,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    lines: list[str] = []
    for chunk in _chunks(words):
        chunk_start = max(0.0, float(chunk[0].get("start") or 0.0))
        chunk_end = max(
            chunk_start + 0.3, float(chunk[-1].get("end") or chunk_start + 0.3)
        ) + 0.10
        for index, item in enumerate(chunk):
            start = min(chunk_end, max(chunk_start, float(item.get("start") or chunk_start)))
            end = min(chunk_end, max(start + 0.10, float(item.get("end") or start + 0.10)))
            if end <= start:
                end = start + 0.10
            text = _karaoke_text(chunk, index)
            lines.append(
                f"Dialogue: 0,{_timestamp(start)},{_timestamp(end)},Caption,,0,0,0,,"
                f"{_POSITION}{text}"
            )
    destination.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    _append_hook_badge(destination, hook_headline)
    _append_number_overlay(destination, number_overlay)
    log.info("V2 ASS captions: %s event(s) → %s", len(lines), destination.name)
    return destination


def _beat_filter(scene: int, beat: int, duration: float, reveal: bool) -> str:
    """Build one cinematic beat: punch-in, detail crop, pull-out or reveal."""
    frames = max(2, int(round(duration * FPS)))
    centred_x = "iw/2-(iw/zoom/2)"
    centred_y = "ih/2-(ih/zoom/2)"
    if reveal:
        zoom = f"min(1.14,1.04+0.08*in/{frames})"
        x_expr = f"max(0,min(iw-iw/zoom,{centred_x}+3*sin(in/2)))"
        y_expr = f"max(0,min(ih-ih/zoom,{centred_y}+3*cos(in/3)))"
    elif beat == 0 and scene % 2 == 0:
        zoom = f"min(1.15,1.02+0.13*in/{frames})"  # punch-in
        x_expr = f"{centred_x}+2*sin(in/12)"
        y_expr = centred_y
    elif beat == 1:
        zoom = "1.22"  # detail crop, slow drift toward the subject
        x_expr = f"max(0,min(iw-iw/zoom,(iw-iw/zoom)*min(1,in/{frames})))"
        y_expr = f"max(0,min(ih-ih/zoom,{centred_y}+4*cos(in/14)))"
    else:
        zoom = f"max(1.04,1.18-0.14*in/{frames})"  # slow pull-out
        x_expr = centred_x
        y_expr = f"max(0,min(ih-ih/zoom,{centred_y}+3*sin(in/15)))"
    return (
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={WIDTH}:{HEIGHT},setsar=1,fps={FPS},"
        "eq=contrast=1.08:saturation=1.06:brightness=-0.01,"
        f"zoompan=z='{zoom}':x='{x_expr}':y='{y_expr}':"
        f"d=1:s={WIDTH}x{HEIGHT}:fps={FPS},"
        "noise=alls=3:allf=t,"
        "vignette=PI/6,"
        "format=yuv420p"
    )


def _render_beat(
    image: Path, destination: Path, beat_filter: str, duration: float, config: Config
) -> None:
    """Encode one still image into a short motion clip with one FFmpeg process."""
    command = [
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1",
        "-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.3f}",
        "-i", image.name,
        "-vf", beat_filter,
        "-an",
        "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "25",
        "-x264-params", "ref=1:bframes=0:mbtree=0:rc-lookahead=0:sync-lookahead=0:sliced-threads=0",
        "-pix_fmt", "yuv420p", "-r", str(FPS), "-t", f"{duration:.3f}",
        destination.name,
    ]
    run_command(command, cwd=image.parent, timeout=300)


def _concat_clips(clips: list[Path], destination: Path, workdir: Path, config: Config) -> None:
    """Stream-copy the beats into video_raw.mp4 (no re-encoding, no RAM load)."""
    listing = workdir / "concat.txt"
    listing.write_text(
        "\n".join(f"file '{clip.name}'" for clip in clips) + "\n", encoding="utf-8"
    )
    run_command(
        [
            config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1",
            "-f", "concat", "-safe", "0", "-i", listing.name,
            "-c", "copy", "-movflags", "+faststart", destination.name,
        ],
        cwd=workdir,
        timeout=300,
    )


def _finalize(
    raw: Path,
    captions: Path,
    audio_path: Path,
    destination: Path,
    workdir: Path,
    config: Config,
    vo_duration: float | None = None,
) -> None:
    """Burn captions, mux the mixed audio and write a faststart yuv420p MP4.

    Never truncate narration: video is padded to cover the full audio duration.
    """
    audio_duration = probe_duration(audio_path, config)
    if audio_duration <= 0:
        raise RuntimeError("V2 mixed audio duration is unreadable")
    frames = math.ceil(max(audio_duration, vo_duration or 0) * FPS)
    command = [
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1",
        "-i", raw.name,
        "-i", str(audio_path.resolve()),
        "-vf", f"tpad=stop_mode=clone:stop=-1,trim=end_frame={frames},ass=captions.ass:shaping=complex",
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-threads", "1", "-preset", "superfast", "-crf", "26",
        "-maxrate", "1.8M", "-bufsize", "2.5M",
        "-x264-params", "ref=1:bframes=0:mbtree=0:rc-lookahead=0:sync-lookahead=0:sliced-threads=0",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
        "-movflags", "+faststart",
        str(destination.resolve()),
    ]
    run_command(command, cwd=workdir, timeout=600)


MIN_SCENE_SECONDS = 0.85
MAX_WORDS_PER_SECOND = 8.0
MAX_CHARS_PER_SECOND = 48.0


def validate_word_timings(words: list[dict], total: float) -> list[str]:
    """Deterministic pre-render check for collapsed/overlapping word timings."""
    issues: list[str] = []
    if not words:
        return issues
    limit = max(0.1, float(total or 0.1))
    prev_end = 0.0
    for index, item in enumerate(words, start=1):
        if not isinstance(item, dict):
            issues.append(f"word {index} is not an object")
            continue
        try:
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or 0.0)
        except (TypeError, ValueError):
            issues.append(f"word {index} has unreadable timestamps")
            continue
        if start < -0.05 or end <= start:
            issues.append(f"word {index} has non-positive duration ({start:.3f}-{end:.3f})")
            continue
        if end > limit + 0.1:
            issues.append(f"word {index} ends past audio ({end:.3f} > {limit:.3f})")
        if start < prev_end - 0.05:
            issues.append(f"word {index} overlaps previous word ({start:.3f} < {prev_end:.3f})")
        prev_end = max(prev_end, end)
    span = max(0.1, prev_end - max(0.0, float(words[0].get("start") or 0.0)))
    density = len(words) / span
    if density > 12.0:
        issues.append(f"word density {density:.1f}/s is implausible (collapsed timestamps)")
    return issues


def validate_scene_boundaries(
    boundaries: list[float],
    words: list[dict] | None = None,
    *,
    duration: float = 0.0,
) -> list[str]:
    """Enforce minimum scene duration, monotonicity and sane word/char density."""
    issues: list[str] = []
    if len(boundaries) != SCENES + 1:
        issues.append(f"expected {SCENES + 1} scene boundaries, got {len(boundaries)}")
        return issues
    if any(b <= a for a, b in zip(boundaries, boundaries[1:])):
        issues.append("scene timestamps are not strictly increasing")
        return issues
    for scene, (start, end) in enumerate(zip(boundaries, boundaries[1:]), start=1):
        span = end - start
        if span < MIN_SCENE_SECONDS:
            issues.append(f"scene {scene} duration {span:.3f}s below {MIN_SCENE_SECONDS}s")
        if not words:
            continue
        scene_words = [
            w for w in words
            if isinstance(w, dict) and float(w.get("start") or 0.0) >= start - 0.05
            and float(w.get("start") or 0.0) < end
        ]
        if not scene_words:
            continue
        wps = len(scene_words) / span
        cps = sum(len(str(w.get("word") or "")) for w in scene_words) / span
        if wps > MAX_WORDS_PER_SECOND or cps > MAX_CHARS_PER_SECOND:
            issues.append(
                f"scene {scene} density too high ({wps:.1f} words/s, {cps:.1f} chars/s)"
            )
    if duration > 0 and abs(boundaries[-1] - duration) > 0.05:
        issues.append(f"final scene boundary {boundaries[-1]:.3f}s mismatches audio {duration:.3f}s")
    return issues


def render_v2_video(
    shots: list[dict],
    images: list[Path],
    words: list[dict],
    audio_path: Path,
    destination: Path,
    config: Config = CFG,
    workdir: Path | None = None,
    captions_path: Path | None = None,
    vo_path: Path | None = None,
    hook_headline: str = "",
    number_overlay: str = "",
) -> dict[str, Any]:
    """Render up to six scenes into twelve beats and a captioned final video.

    Each scene loads exactly one image, renders its two beats, and deletes its
    working copy before the next scene. The temporary workspace is always
    removed in ``finally``.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    duration = probe_duration(vo_path or audio_path, config)
    if duration <= 0:
        raise RuntimeError("V2 render needs a readable mixed audio track")
    if len(shots) != SCENES or len(images) != SCENES or not all(Path(p).is_file() for p in images):
        raise RuntimeError("V2 requires six approved shots and six generated images")
    word_issues = validate_word_timings(words, duration)
    if word_issues:
        raise RuntimeError("V2 word timing validation failed: " + "; ".join(word_issues[:8]))
    scene_count = SCENES
    boundaries = [0.0]
    word_offset = 0
    for shot in shots[:-1]:
        word_offset += len(str(shot.get("text") or "").split())
        index = len(boundaries)
        proportional = index * duration / SCENES
        candidate = float(words[word_offset]["start"]) if 0 < word_offset < len(words) else proportional
        low = boundaries[-1] + MIN_SCENE_SECONDS
        high = duration - (SCENES - index) * MIN_SCENE_SECONDS
        if high < low or not (low <= candidate <= high):
            log.warning(
                "V2 scene boundary %s clamped/adjusted from %.3f to proportional %.3f",
                index + 1, candidate, proportional,
            )
            candidate = proportional
        boundaries.append(max(low, min(candidate, high)))
    # Final boundary must cover full audio (padded VO) so narration never gets cut.
    boundaries.append(duration)
    scene_issues = validate_scene_boundaries(boundaries, words, duration=duration)
    if scene_issues:
        raise RuntimeError("V2 scene timing validation failed: " + "; ".join(scene_issues[:8]))

    workspace = workdir or Path(tempfile.mkdtemp(prefix="klipr_v2_render_"))
    owns_workspace = workdir is None
    workspace.mkdir(parents=True, exist_ok=True)
    clips: list[Path] = []
    checkpoints: list[dict[str, Any]] = []
    try:
        checkpoint("render_start", duration=round(duration, 3), scene_count=scene_count)
        captions = workspace / "captions.ass"
        if captions_path and Path(captions_path).exists():
            if Path(captions_path).resolve() != captions.resolve():
                shutil.copyfile(captions_path, captions)
            _append_hook_badge(captions, hook_headline)
            _append_number_overlay(captions, number_overlay)
        else:
            build_ass(
                words, captions, config,
                hook_headline=hook_headline, number_overlay=number_overlay,
            )
        checkpoints.append(checkpoint("captions_ready"))
        durations = beat_durations(boundaries)

        for scene in range(scene_count):
            source = Path(images[scene])
            suffix = source.suffix.lower() if source.suffix.lower() in _IMAGE_SUFFIXES else ".jpg"
            local = workspace / f"scene_{scene:02d}{suffix}"
            shutil.copyfile(source, local)
            gc.collect()
            checkpoints.append(checkpoint(f"plate_{scene + 1}_loaded", scene=scene + 1))
            checkpoints.append(checkpoint(f"plate_{scene + 1}", scene=scene + 1))
            try:
                for beat in range(BEATS_PER_SCENE):
                    index = scene * BEATS_PER_SCENE + beat
                    beat_duration = durations[index]
                    clip = workspace / f"beat_{index:02d}.mp4"
                    reveal = scene == min(3, scene_count - 1) and beat == 1
                    _render_beat(
                        local, clip, _beat_filter(scene, beat, beat_duration, reveal),
                        beat_duration, config,
                    )
                    clips.append(clip)
                    checkpoints.append(checkpoint(f"beat_{index + 1}_rendered", scene=scene + 1, beat=beat + 1))
            finally:
                # Release the plate before opening the next scene.
                local.unlink(missing_ok=True)
                gc.collect()

        raw = workspace / "video_raw.mp4"
        checkpoints.append(checkpoint("concat_start", clips=len(clips)))
        _concat_clips(clips, raw, workspace, config)
        # Remove beat clips before final encode.
        for clip in clips:
            try:
                clip.unlink(missing_ok=True)
            except Exception:
                pass
        gc.collect()
        checkpoints.append(checkpoint("concat_done"))
        checkpoints.append(checkpoint("concat", clips=len(clips)))

        checkpoints.append(checkpoint("caption_burn_final_mux_start"))
        checkpoints.append(checkpoint("caption_burn"))
        _finalize(raw, captions, audio_path, destination, workspace, config, duration)
        try:
            raw.unlink(missing_ok=True)
        except Exception:
            pass
        gc.collect()
        checkpoints.append(checkpoint("caption_burn_final_mux_done", size_bytes=destination.stat().st_size if destination.exists() else 0))
        checkpoints.append(checkpoint("final_mux", size_bytes=destination.stat().st_size if destination.exists() else 0))

        if not destination.exists() or destination.stat().st_size < 50_000:
            raise RuntimeError("V2 render finished but produced an unusable MP4")
        final_duration = probe_duration(destination, config)
        video_duration = float(run_command([
            config.ffprobe_bin, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=duration", "-of", "default=nw=1:nk=1",
            str(destination),
        ], timeout=60).stdout.strip())
        # Hard guard: narration must never be cut short by a shorter video bed.
        if video_duration < duration:
            raise RuntimeError(
                f"V2 MP4 shorter than padded voice (video={video_duration:.6f}s, vo={duration:.6f}s)"
            )
        checkpoints.append(checkpoint(
            "duration_verified",
            video_duration=video_duration,
            vo_duration=duration,
            audio_duration=probe_duration(audio_path, config),
        ))
        log.info(
            "V2 render complete: %s clips, %.1fs (audio %.1fs), %.1f MB",
            len(clips), final_duration, duration, destination.stat().st_size / (1024 * 1024),
        )
        return {
            "path": destination,
            "clips": len(clips),
            "duration": round(final_duration, 3),
            "video_duration": video_duration,
            "vo_duration": duration,
            "size": destination.stat().st_size,
            "rss_checkpoints": checkpoints,
        }
    finally:
        if owns_workspace:
            shutil.rmtree(workspace, ignore_errors=True)


__all__ = ["build_ass", "render_v2_video", "validate_word_timings", "validate_scene_boundaries"]

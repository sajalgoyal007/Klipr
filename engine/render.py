"""FFmpeg renderer: vertical scene plates + voiceover + burned-in captions.

v4 changes:
  • cuts every 2.5–3.5 seconds by splitting scene plates into motion segments;
  • alternates slow Ken Burns zoom-in and pans on every scene;
  • contrast/saturation lift plus a dark `vignette=PI/4` so captions pop;
  • synthesizes a zero-cost suspense drone + heartbeat bed (`aevalsrc` +
    `anoisesrc`) mixed under the voiceover with `amix` at volume 0.09;
  • uses inline `-filter_complex` by default with `-/filter_complex` and legacy
    fallbacks, and escapes subtitle paths so Windows drive letters never break.
"""

from __future__ import annotations

import logging
import math
import shutil
from pathlib import Path
from typing import Any

from captions import build_ass
from config import CFG, Config
from media import make_gradient_card, probe_duration
from utils import run_command

log = logging.getLogger("klipr.render")

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".ppm", ".tif", ".tiff"}


def _ensure_ffmpeg(config: Config) -> None:
    binary = config.ffmpeg_bin
    if Path(binary).is_file():
        return
    if shutil.which(binary) is None:
        raise RuntimeError(
            f"FFmpeg not found ({binary}). Install it and set FFMPEG_BIN in engine/.env. "
            "Windows: winget install Gyan.FFmpeg   macOS: brew install ffmpeg   "
            "Linux: sudo apt install ffmpeg"
        )


def scene_durations(scenes: list[dict[str, Any]], total_duration: float) -> list[float]:
    """Split the voiceover duration across scenes proportionally to word count."""
    if not scenes:
        return [total_duration]
    weights = [max(3, len(str(scene.get("text", "")).split())) for scene in scenes]
    total_weight = sum(weights)
    durations = [total_duration * weight / total_weight for weight in weights]

    # Never let a scene flash by; take time from the longest ones.
    minimum = min(2.4, total_duration / len(scenes))
    for _ in range(20):
        short = [i for i, value in enumerate(durations) if value < minimum]
        if not short:
            break
        deficit = sum(minimum - durations[i] for i in short)
        donors = sorted(
            (i for i, value in enumerate(durations) if value > minimum),
            key=lambda i: durations[i],
            reverse=True,
        )
        if not donors:
            break
        for i in short:
            durations[i] = minimum
        for i in donors:
            if deficit <= 0:
                break
            give = min(deficit, durations[i] - minimum)
            durations[i] -= give
            deficit -= give
    return [round(max(1.0, value), 3) for value in durations]


def plan_cuts(
    durations: list[float],
    min_cut: float = 2.5,
    max_cut: float = 3.5,
) -> list[tuple[int, float]]:
    """Return `(scene_index, duration)` visual segments across the whole reel.

    Cuts are laid out uniformly so the picture changes roughly every 3 seconds
    regardless of sentence length. Each segment borrows the clip of the scene
    playing at its midpoint, which keeps b-roll loosely aligned with narration
    while guaranteeing fast viral pacing.
    """
    total = sum(max(0.1, float(value)) for value in durations)
    if total <= 0 or not durations:
        return []
    min_cut = max(0.5, float(min_cut))
    max_cut = max(min_cut, float(max_cut))

    count = max(1, math.ceil(total / max_cut))
    segment = total / count
    # A short total can make uniform cuts slightly too fast/slow; prefer the
    # closest legal split rather than flashing sub-second clips.
    while count > 1 and segment < min_cut:
        longer = total / (count - 1)
        if longer <= max_cut + 0.25:
            count -= 1
            segment = longer
        break

    bounds: list[float] = []
    running = 0.0
    for value in durations:
        running += max(0.1, float(value))
        bounds.append(running)

    cuts: list[tuple[int, float]] = []
    cursor = 0.0
    for index in range(count):
        length = segment if index < count - 1 else total - cursor
        midpoint = cursor + length / 2
        scene_index = next(
            (i for i, boundary in enumerate(bounds) if midpoint <= boundary + 1e-6),
            len(bounds) - 1,
        )
        cuts.append((scene_index, round(max(0.1, length), 3)))
        cursor += length
    return cuts


def _escape_filter_path(path: Path, workdir: Path) -> str:
    """Escape a path for an FFmpeg filter argument.

    Relative POSIX-style paths are safest. Windows drive-letter colons,
    backslashes, quotes, commas and brackets are escaped for libass.
    """
    try:
        value = path.resolve().relative_to(workdir.resolve()).as_posix()
    except ValueError:
        value = path.as_posix()
    value = value.replace("\\", "/")
    for token, replacement in (
        (":", r"\:"),
        ("'", r"\'"),
        ("[", r"\["),
        ("]", r"\]"),
        (",", r"\,"),
    ):
        value = value.replace(token, replacement)
    return value


def _motion(index: int, duration: float, config: Config) -> tuple[str, str, str]:
    """Return alternating Ken Burns moves with a subtle handheld drift.

    Motion always starts at 1.08x (so the frame is cropped inside the plate and
    bottom-right generator badges like `pollinations.ai` fall outside the frame)
    and pushes to 1.14x. `in` (input frame count) is used instead of `on`: with
    `d=1` the meaning of `on` varies between FFmpeg builds, while `in` always
    advances one per frame. A tiny `sin`/`cos` drift plus clamped crop offsets
    keeps the frame inside the plate.
    """
    frames = max(2, int(round(duration * config.video_fps)))
    mode = index % 3
    centered_x = "iw/2-(iw/zoom/2)"
    centered_y = "ih/2-(ih/zoom/2)"
    if mode == 0:  # slow push-in with handheld float
        return (
            f"min(1.08+0.06*in/{frames},1.14)",
            f"max(0,min(iw-iw/zoom,{centered_x}+2*sin(in/9)))",
            f"max(0,min(ih-ih/zoom,{centered_y}+2*cos(in/11)))",
        )
    if mode == 1:  # push-in while panning right
        return (
            "1.14",
            f"max(0,min(iw-iw/zoom,(iw-iw/zoom)*min(1,in/{frames})))",
            f"max(0,min(ih-ih/zoom,{centered_y}+2*sin(in/10)))",
        )
    # push-in while panning left
    return (
        "1.14",
        f"max(0,min(iw-iw/zoom,(iw-iw/zoom)*(1-min(1,in/{frames}))))",
        f"max(0,min(ih-ih/zoom,{centered_y}+2*cos(in/10)))",
    )


def _segment_filter(index: int, duration: float, config: Config) -> str:
    """Scale/crop a plate, add motion, grain and grading, then flash the cut."""
    width, height, fps = config.video_width, config.video_height, config.video_fps
    zoom, x_expr, y_expr = _motion(index, duration, config)
    flash = "" if index == 0 else "fade=t=in:st=0:d=0.10:color=white,"
    return (
        f"[{index}:v]"
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps={fps},"
        "eq=contrast=1.12:saturation=1.18:brightness=-0.02,"
        f"zoompan=z='{zoom}':x='{x_expr}':y='{y_expr}':"
        f"d=1:s={width}x{height}:fps={fps},"
        "noise=alls=12:allf=t,"
        "vignette=angle=PI/4,"
        f"drawbox=x=0:y=1220:w={width}:h=700:color=black@0.18:t=fill,"
        f"drawbox=x=0:y=0:w={width}:h=220:color=black@0.10:t=fill,"
        f"{flash}"
        f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,format=yuv420p[v{index}]"
    )


def _build_inputs(
    scenes: list[dict[str, Any]],
    clip_paths: list[Path | None],
    cuts: list[tuple[int, float]],
    workdir: Path,
    config: Config,
) -> tuple[list[str], list[str], int]:
    inputs: list[str] = []
    filters: list[str] = []
    used_gradients: set[int] = set()
    resolved: dict[int, Path] = {}

    for input_index, (scene_index, duration) in enumerate(cuts):
        clip = resolved.get(scene_index)
        if clip is None:
            clip = clip_paths[scene_index] if scene_index < len(clip_paths) else None
            if not clip or not clip.exists() or clip.stat().st_size < 8_000:
                clip = make_gradient_card(scene_index, workdir)
                used_gradients.add(scene_index)
            resolved[scene_index] = clip

        suffix = clip.suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            inputs += [
                "-loop", "1", "-framerate", str(config.video_fps),
                "-t", f"{duration:.3f}", "-i", clip.name,
            ]
        else:
            inputs += ["-stream_loop", "-1", "-t", f"{duration:.3f}", "-i", clip.name]
        filters.append(_segment_filter(input_index, duration, config))

    if used_gradients:
        log.info("Using generated gradient plates for scenes: %s", sorted(used_gradients))
    return inputs, filters, len(cuts)


def _ffmpeg_command(
    inputs: list[str],
    filter_arg: str,
    filter_value: str,
    audio_name: str,
    audio_index: int,
    total: float,
    destination: Path,
    config: Config,
) -> list[str]:
    return [
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
        *inputs,
        "-i", audio_name,
        filter_arg, filter_value,
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-maxrate", "2500k", "-bufsize", "5000k",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.2",
        "-r", str(config.video_fps),
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart",
        "-t", f"{total:.3f}",
        destination.name,
    ]


def _audio_filters(audio_index: int, total: float, config: Config) -> list[str]:
    """Voiceover + a zero-cost suspense drone/heartbeat bed, mixed with `amix`."""
    volume = max(0.0, min(0.5, float(config.music_volume)))
    air_volume = max(0.0, volume / 4)
    pulse_volume = max(0.0, volume * 0.9)
    return [
        f"[{audio_index}:a]apad,atrim=duration={total:.3f},asetpts=PTS-STARTPTS,"
        "aformat=sample_rates=48000:channel_layouts=stereo[voice]",
        # Deep atmospheric drone: 52Hz root + 104Hz octave with slow tremolo.
        "aevalsrc=exprs='0.55*sin(2*PI*52*t)*(0.55+0.45*sin(2*PI*0.20*t))"
        "+0.25*sin(2*PI*104*t)*(0.60+0.40*sin(2*PI*0.31*t))'"
        f":s=48000:d={total:.3f},lowpass=f=180,volume={volume:.4f},"
        "aformat=sample_rates=48000:channel_layouts=stereo[bed]",
        # Heartbeat: two low thumps per ~0.9s cycle, sharpened by a high power.
        "aevalsrc=exprs='0.90*sin(2*PI*48*t)*pow(abs(sin(PI*1.10*t)),10)"
        "+0.55*sin(2*PI*43*t)*pow(abs(sin(PI*1.10*(t-0.17))),10)'"
        f":s=48000:d={total:.3f},lowpass=f=120,volume={pulse_volume:.4f},"
        "aformat=sample_rates=48000:channel_layouts=stereo[pulse]",
        # Airy brown noise at a fraction of the bed so it never feels silent.
        f"anoisesrc=color=brown:amplitude=0.30:d={total:.3f}:sample_rate=48000,"
        f"lowpass=f=160,highpass=f=35,volume={air_volume:.5f},"
        "aformat=sample_rates=48000:channel_layouts=stereo[air]",
        "[voice][bed][pulse][air]amix=inputs=4:duration=first:dropout_transition=0,"
        "loudnorm=I=-14:TP=-1.5:LRA=11[aout]",
    ]


def render_video(
    scenes: list[dict[str, Any]],
    words: list[dict[str, Any]],
    audio_path: Path,
    clip_paths: list[Path | None],
    destination: Path,
    config: Config = CFG,
) -> Path:
    """Render a 1080x1920 MP4 and return its path.

    All inputs live in `destination.parent`; FFmpeg runs with that directory as
    its CWD. Only relative names are passed to filters, which avoids the classic
    Windows drive-letter colon escaping failure inside `subtitles=`.
    """
    _ensure_ffmpeg(config)
    workdir = destination.parent
    audio_duration = probe_duration(audio_path, config)
    total = round(min(58.0, max(6.0, audio_duration + 0.40)), 3)
    durations = scene_durations(scenes, total)
    cuts = plan_cuts(durations, config.scene_cut_min, config.scene_cut_max)
    cut_count = len(cuts)

    ass_path = build_ass(
        words, workdir / "captions.ass", total, config,
        scenes=scenes, durations=durations,
    )

    # ---- scene inputs + alternating kinetic motion -------------------------
    inputs, filters, segment_count = _build_inputs(
        scenes, clip_paths, cuts, workdir, config
    )

    # ---- concat + captions --------------------------------------------------
    concat_inputs = "".join(f"[v{i}]" for i in range(segment_count))
    subtitle_path = _escape_filter_path(ass_path, workdir)
    filters.append(f"{concat_inputs}concat=n={segment_count}:v=1:a=0[reel]")
    filters.append(f"[reel]subtitles=filename='{subtitle_path}'[vout]")

    # ---- voiceover + procedural music bed ----------------------------------
    filters.extend(_audio_filters(segment_count, total, config))

    inline_filters = ";".join(filters)
    filter_script = workdir / "filters.txt"
    filter_script.write_text(";\n".join(filters), encoding="utf-8")

    # Inline is the modern, most compatible path. `-/filter_complex` is the
    # FFmpeg 7+ replacement for the removed `-filter_complex_script`; the old
    # option remains as a final fallback for pre-7 builds.
    variants = [
        ("-filter_complex", inline_filters),
        ("-/filter_complex", filter_script.name),
        ("-filter_complex_script", filter_script.name),
    ]

    log.info(
        "Rendering %s scenes / %s cuts → %s (%.1fs)",
        len(scenes), cut_count, destination.name, total,
    )
    last_error: Exception | None = None
    for filter_arg, filter_value in variants:
        command = _ffmpeg_command(
            inputs, filter_arg, filter_value, audio_path.name,
            segment_count, total, destination, config,
        )
        try:
            run_command(command, cwd=workdir, timeout=900)
            last_error = None
            log.info("Render succeeded with %s", filter_arg)
            break
        except RuntimeError as exc:
            last_error = exc
            message = str(exc).lower()
            is_option_error = (
                "unrecognized option" in message
                or "option not found" in message
                or "option '" + filter_arg.strip("-/") + "'" in message
            )
            if filter_arg == "-filter_complex" and ("subtitles" in message):
                raise RuntimeError(
                    "This FFmpeg build lacks the libass 'subtitles' filter. Install a full "
                    "build (gyan.dev on Windows, brew install ffmpeg on macOS)."
                ) from exc
            if not is_option_error:
                raise
            log.warning("%s unsupported by this FFmpeg build — trying next method", filter_arg)

    if last_error is not None:
        raise last_error

    if not destination.exists() or destination.stat().st_size < 50_000:
        raise RuntimeError("FFmpeg finished but produced an unusable MP4")
    log.info("Render complete: %.1f MB", destination.stat().st_size / (1024 * 1024))
    return destination

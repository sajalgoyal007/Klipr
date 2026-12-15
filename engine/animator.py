"""Shared helpers retained from the original Pillow animator.

The final frames are rendered by ``web_renderer.py`` (headless Chromium + SVG),
so the old Pillow scene/puppet drawing code is gone. Only the timing, scene
interpretation, score/SFX and lip-sync helpers that the web renderer and the
producer still import live here.
"""

from __future__ import annotations

import array
import logging
import math
import wave
from pathlib import Path
from typing import Any

from config import Config
from utils import run_command

log = logging.getLogger("klipr.animator")

# ---------------------------------------------------------------------------
# Scene interpretation
# ---------------------------------------------------------------------------
_KNOWN_TEMPLATES = {
    "krishna_child",
    "sage_rishi",
    "modern_narrator",
    "yashoda_maa",
    "villager_listener",
}
_EMOTION_CYCLE = ("curious", "emotional", "surprised", "happy", "emotional", "curious")
# True katha staging: alternate over-the-shoulder listener, over-the-shoulder
# speaker, and a hero face close-up so no story sits on a static wide shot.
# Ten entries: a 10-beat micro-scene story never repeats a composition.
_SHOT_CYCLE = (
    "hero", "ots_listener", "ots_krishna", "hero", "ots_listener",
    "ots_krishna", "hero", "ots_listener", "ots_krishna", "hero",
)
# The galaxy reveal is only allowed on one climax beat.
_CLIMAX_COSMIC_TERMS = (
    "ब्रह्मांड", "ब्रह्माण्ड", "विश्व", "brahmand", "brahmaand", "cosmos", "universe",
)
_KRISHNA_TERMS = (
    "krishna", "radha", "braj", "gokul", "vrindavan", "flute", "peacock",
    "temple", "diya", "bhakti", "devotional", "bhagwan", "kanha", "gopal",
    "कृष्ण", "राधा", "बृज", "गोकुल", "वृंदावन", "बांसुरी", "मोर", "मंदिर",
    "दीया", "भक्ति", "भगवान", "कान्हा", "गोपाल", "माखन",
)
_SAGE_TERMS = (
    "sage", "rishi", "sadhu", "monk", "guru", "ashram", "hermit", "wise",
    "old man", "elder", "tapasvi", "meditation", "gita", "veda", "moral",
    "ऋषि", "साधु", "गुरु", "आश्रम", "तपस्वी", "बूढ़े", "ज्ञानी", "कथा",
    "नैतिक", "गीता", "वेद", "ध्यान", "मुनि",
)


def _scene_text(scene: dict[str, Any]) -> str:
    return " ".join(
        str(scene.get(key) or "")
        for key in ("text", "keywords", "image_prompt", "emotion", "gesture")
    ).lower()


def template_for_scene(scene: dict[str, Any]) -> str:
    """Pick a consistent character template from the scene's words."""
    explicit = str(scene.get("character") or scene.get("template") or "").strip().lower()
    if explicit in _KNOWN_TEMPLATES:
        return explicit
    text = _scene_text(scene)
    if any(term in text for term in _KRISHNA_TERMS):
        return "krishna_child"
    if any(term in text for term in _SAGE_TERMS):
        return "sage_rishi"
    return "modern_narrator"


def _scene_is_climax_cosmic(scene: dict[str, Any]) -> bool:
    """True only for the strong Brahmand / universe climax words."""
    text = _scene_text(scene)
    return any(term in text for term in _CLIMAX_COSMIC_TERMS)


def _plan_shots(scenes: list[dict[str, Any]]) -> tuple[list[str], int | None]:
    """Plan a clean, non-repeating katha shot sequence and one cosmic climax."""
    cosmic_index: int | None = None
    # pick a mid/late beat as climax for 10-scene stories
    candidates = [index for index in (5, 6, 7, 3) if index < len(scenes)]
    for index in candidates:
        if _scene_is_climax_cosmic(scenes[index]):
            cosmic_index = index
            break

    shots: list[str] = []
    offset = 2 if cosmic_index == 3 else 0
    for index, _scene in enumerate(scenes):
        shot = _SHOT_CYCLE[(index + offset) % len(_SHOT_CYCLE)]
        if index == cosmic_index:
            shot = "hero"
        if shots and shots[-1] == shot:
            shot = "ots_listener" if shot != "ots_listener" else "ots_speaker"
        shots.append(shot)
    return shots, cosmic_index


def scene_sfx_cues(
    scenes: list[dict[str, Any]], durations: list[float], total: float
) -> list[tuple[float, str]]:
    """Action-synced SFX at scene boundaries.

    Each scene carries an ``sfx`` tag (roar/splash/suspense/whoosh/chime)
    inferred from its Hindi action text. The cue fires at the cut so the loudest
    moment of the beat is also the loudest moment of the edit.
    """
    cues: list[tuple[float, str]] = []
    start = 0.0
    for index, duration in enumerate(durations):
        scene = scenes[index] if index < len(scenes) else {}
        kind = str(scene.get("sfx") or "whoosh").strip().lower()
        if kind not in {"roar", "splash", "suspense", "whoosh", "chime"}:
            kind = "whoosh"
        if start > 0.2:
            cues.append((round(start + 0.02, 3), kind))
            # a soft whoosh underlay keeps cuts feeling connected
            if kind != "whoosh":
                cues.append((round(start + 0.10, 3), "whoosh"))
        start += duration
    return [
        (time, kind)
        for time, kind in cues
        if 0.2 < time < max(0.6, float(total) - 0.25)
    ]


def build_sfx_track(
    workdir: Path,
    cues: list[tuple[float, str]],
    config: Config,
    duration: float,
) -> Path | None:
    """Synthesize action-synced SFX (roar/splash/suspense/chime/whoosh)."""
    if not cues:
        return None
    target = workdir / "scene_sfx.wav"
    terms: list[str] = []
    for start, kind in cues:
        u = f"max(t-{start:.3f},0)"
        g = f"gt(t,{start:.3f})*lt(t,{start + 1.20:.3f})"
        if kind == "roar":
            # deep bass rumble + growl harmonics for दहाड़/शेर
            expr = (
                f"({g}*(0.55*sin(2*PI*58*{u})*exp(-{u}*3.2)"
                f"+0.28*sin(2*PI*92*{u})*exp(-{u}*4.0)"
                f"+0.16*sin(2*PI*140*{u}+1.2*sin(2*PI*35*{u}))*exp(-{u}*5.5)))"
            )
        elif kind == "splash":
            # water splash: noisy burst + low thud
            expr = (
                f"({g}*(0.22*sin(2*PI*90*{u})*exp(-{u}*8.0)"
                f"+0.18*sin(2*PI*420*{u})*exp(-{u}*5.0)"
                f"+0.10*sin(2*PI*1200*{u})*exp(-{u}*9.0)"
                f"+0.06*sin(2*PI*2600*{u})*exp(-{u}*12.0)))"
            )
        elif kind == "suspense":
            # rising suspense riser
            expr = (
                f"({g}*(0.18*sin(2*PI*(220+520*{u})*{u})*exp(-{u}*2.2)"
                f"+0.10*sin(2*PI*(440+260*{u})*{u})*exp(-{u}*2.8)))"
            )
        elif kind == "chime":
            # bright chime for clever/wise moments
            expr = (
                f"({g}*(0.22*sin(2*PI*880*{u})*exp(-{u}*4.5)"
                f"+0.14*sin(2*PI*1320*{u})*exp(-{u}*5.5)"
                f"+0.08*sin(2*PI*1760*{u})*exp(-{u}*7.0)))"
            )
        else:  # whoosh
            expr = (
                f"({g}*(0.18*sin(2*PI*(180+1400*{u})*{u})*exp(-{u}*7.0)"
                f"+0.05*sin(2*PI*70*{u})*exp(-{u}*6.0)))"
            )
        terms.append(expr)
    if not terms:
        return None
    mix = "+".join(terms)
    lavfi = f"aevalsrc='{mix}':c=mono:s=44100:d={max(1.0, float(duration)):.3f}"
    try:
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", lavfi,
                "-af", "highpass=f=45,lowpass=f=6500,alimiter=limit=0.92",
                "-c:a", "pcm_s16le", str(target),
            ],
            timeout=120,
        )
    except Exception as exc:
        log.warning("Scene SFX build failed (%s)", exc)
        return None
    if not target.exists() or target.stat().st_size < 2_000:
        return None
    return target


# ---------------------------------------------------------------------------
# Audio → lip-sync amplitudes
# ---------------------------------------------------------------------------
def _to_wav(audio_path: Path, workdir: Path, config: Config) -> Path:
    """Decode any voiceover (MP3 from edge-tts) into mono 16 kHz PCM WAV."""
    target = workdir / "animator_voice.wav"
    run_command(
        [
            config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(audio_path), "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "pcm_s16le", str(target),
        ],
        timeout=180,
    )
    if not target.exists() or target.stat().st_size < 1000:
        raise RuntimeError("Could not decode the voiceover for lip-sync")
    return target


def _ambient_bed(
    workdir: Path,
    duration: float,
    config: Config,
    transitions: list[float] | None = None,
    fade_tail: float = 1.0,
) -> Path | None:
    """Warm cinematic katha score with subtle scene-transition SFX.

    The bed is a tanpura-style drone, a slow flute motif and a shimmering top
    line, with a soft low thud + airy whoosh at every scene change. It is mixed
    under the dialogue at ``ANIMATED_MUSIC_VOLUME`` and ends on a clean
    fade-out so the final word never collides with a hard cut. A royalty-free
    loop dropped into ``engine/assets/`` is layered underneath when present.
    """
    target = workdir / "ambient_bed.wav"
    d = max(4.0, float(duration))
    tail = max(0.2, min(float(fade_tail or 1.0), d - 0.4))
    fade_out = max(0.0, d - tail)
    transitions = sorted(
        {
            round(float(value), 3)
            for value in (transitions or [])
            if 0.35 < float(value) < d - 0.35
        }
    )

    # Each transition gets a short thud (68 Hz), an airy rising whoosh and a
    # tiny bell. The `max(t-start,0)` clamp keeps the envelope finite before the
    # gate opens; the gate itself silences it everywhere else.
    sfx_terms: list[str] = []
    for start in transitions:
        u = f"max(t-{start:.3f},0)"
        gate = f"gt(t,{start:.3f})*lt(t,{start + 0.75:.3f})"
        sfx_terms.append(
            f"({gate}*(0.42*sin(2*PI*68*{u})*exp(-{u}*9.0)"
            f"+0.18*sin(2*PI*(180+1100*{u})*{u})*exp(-{u}*6.5)"
            f"+0.09*sin(2*PI*880*{u})*exp(-{u}*16.0)))"
        )
    sfx_expr = "+".join(sfx_terms) or "0"

    # Warm score in Raag Bhupali (Sa Re Ga Pa Dha): detuned tanpura pairs, a
    # slow flute motif and a high shimmer. Detuning keeps it organic.
    pad = (
        "(0.13*sin(2*PI*110.00*t)+0.08*sin(2*PI*110.35*t))"
        "+(0.075*sin(2*PI*164.81*t)+0.055*sin(2*PI*165.25*t))"
        "+(0.055*sin(2*PI*220.00*t)+0.040*sin(2*PI*220.55*t))"
        "+(0.030*sin(2*PI*329.63*t))"
    )
    flute = (
        "(0.050*sin(2*PI*659.25*t+0.55*sin(2*PI*0.11*t))"
        "+0.035*sin(2*PI*587.33*t+0.45*sin(2*PI*0.09*t+1.2)))"
        "*(0.55+0.45*sin(2*PI*0.075*t+0.4))"
    )
    shimmer = "0.018*sin(2*PI*1046.50*t+0.7*sin(2*PI*0.13*t))"
    score_expr = f"({pad})+({flute})+({shimmer})+({sfx_expr})"

    score_target = workdir / "ambient_score.wav"
    lavfi = f"aevalsrc='{score_expr}':c=mono:s=44100:d={d:.3f}"
    try:
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", lavfi,
                "-af",
                f"highpass=f=55,lowpass=f=5200,volume=0.72,"
                f"alimiter=limit=0.95,"
                f"afade=t=in:st=0:d=1.6,"
                f"afade=t=out:st={fade_out:.3f}:d={tail:.3f}",
                "-c:a", "pcm_s16le", str(score_target),
            ],
            timeout=120,
        )
    except Exception as exc:  # pragma: no cover - FFmpeg build differences
        log.warning("Cinematic score failed (%s) — continuing without music", exc)
        return None
    if not score_target.exists() or score_target.stat().st_size < 2_000:
        log.warning("Cinematic score is empty — continuing without music")
        return None

    assets_dir = Path(__file__).resolve().parent / "assets"
    suffixes = {".mp3", ".wav", ".ogg", ".m4a", ".flac"}
    loops = (
        sorted(
            path for path in assets_dir.glob("*") if path.suffix.lower() in suffixes
        )
        if assets_dir.exists()
        else []
    )
    if not loops:
        score_target.replace(target)
        log.info(
            "Cinematic score ready: %.1fs, %s transition SFX, %.1fs fade-out",
            d, len(transitions), tail,
        )
        return target

    # Optional real flute / tanpura loop layered beneath the synthesized score.
    source = loops[0]
    asset_target = workdir / "ambient_asset.wav"
    try:
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-stream_loop", "-1", "-i", str(source), "-t", f"{d:.3f}",
                "-af",
                f"lowpass=f=7000,highpass=f=70,"
                f"afade=t=in:st=0:d=2.0,"
                f"afade=t=out:st={fade_out:.3f}:d={tail:.3f}",
                "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(asset_target),
            ],
            timeout=180,
        )
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(asset_target), "-i", str(score_target),
                "-filter_complex",
                "[0:a]volume=0.55[base];[1:a]volume=0.95[score];"
                "[base][score]amix=inputs=2:duration=longest:normalize=0,"
                "alimiter=limit=0.95[a]",
                "-map", "[a]", "-c:a", "pcm_s16le", str(target),
            ],
            timeout=180,
        )
    except Exception as exc:  # pragma: no cover - FFmpeg build differences
        log.warning("Asset layer failed (%s) — using the synthesized score", exc)
        score_target.replace(target)
    else:
        log.info(
            "Cinematic score + acoustic loop ready: %s, %s transition SFX",
            source.name, len(transitions),
        )
    if not target.exists() or target.stat().st_size < 2_000:
        log.warning("Ambient bed is empty — continuing without music")
        return None
    return target


def _read_amplitudes(wav_path: Path, fps: int) -> list[float]:
    """Return a normalized RMS amplitude per video frame from a PCM WAV."""
    with wave.open(str(wav_path), "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        width = handle.getsampwidth()
        frames = handle.getnframes()
        raw = handle.readframes(frames)
    if width != 2:
        raise RuntimeError(f"Unsupported WAV sample width: {width * 8} bit")
    samples = array.array("h")
    samples.frombytes(raw)
    if channels > 1:
        samples = array.array("h", samples[0::channels])
    window = max(1, rate // max(1, fps))
    amplitudes: list[float] = []
    for start in range(0, len(samples), window):
        chunk = samples[start : start + window]
        if not chunk:
            continue
        energy = math.sqrt(sum(value * value for value in chunk) / len(chunk))
        amplitudes.append(energy)
    if not amplitudes:
        return [0.0]
    ordered = sorted(amplitudes)
    peak = ordered[min(len(ordered) - 1, int(len(ordered) * 0.92))] or max(ordered) or 1.0
    return [min(1.0, value / peak) for value in amplitudes]


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------
def scene_durations(scenes: list[dict[str, Any]], total: float) -> list[float]:
    """Spread the voiceover across scenes by spoken word count."""
    if not scenes:
        return []
    weights = [max(3, len(str(scene.get("text") or "").split())) for scene in scenes]
    weight_total = sum(weights) or 1
    durations = [total * weight / weight_total for weight in weights]
    # Keep every scene on screen long enough to register.
    floor = min(1.6, total / max(1, len(scenes)))
    for index in range(len(durations)):
        if durations[index] < floor:
            durations[index] = floor
    scale = total / (sum(durations) or 1)
    return [round(value * scale, 3) for value in durations]


def _escape_filter_path(path: Path, workdir: Path) -> str:
    """Relative POSIX path with the characters libass treats specially escaped."""
    try:
        value = path.resolve().relative_to(workdir.resolve()).as_posix()
    except ValueError:
        value = path.as_posix()
    value = value.replace("\\", "/")
    for token, replacement in (
        (":", r"\:"), ("'", r"\'"), ("[", r"\["), ("]", r"\]"), (",", r"\,"),
    ):
        value = value.replace(token, replacement)
    return value


__all__ = [
    "_ambient_bed",
    "_escape_filter_path",
    "_plan_shots",
    "_read_amplitudes",
    "_to_wav",
    "build_sfx_track",
    "scene_durations",
    "scene_sfx_cues",
    "template_for_scene",
]

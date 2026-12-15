"""Word-timed, burned-in caption generation (ASS / libass).

Produces kinetic "viral creator" captions for Hindi narration:

  • 2–3 words on screen at a time, bold, centered just below frame center
    (size 74, MarginV 560) for high-retention mobile viewing;
  • Unicode-safe tokenizer that preserves Devanagari (\\u0900–\\u097F) and any
    other Unicode letter, so Hindi words are never silently dropped;
  • keeps Devanagari script throughout, using aligned Hindi word timings or
    the exact spoken scene text; Latin captions are never rendered;
  • the currently spoken word turns bright yellow while the rest of the chunk
    stays white, and the whole chunk gets a subtle `\\t` scale pop per word;
  • thick black outline (5) + shadow (3) so captions stay readable over any plate.

No paid transcription or caption service involved.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from config import CFG, Config
from hindi import clean_hindi, devanagari_font, hindi_caption, is_hindi

log = logging.getLogger("klipr.captions")

# A usable caption token contains at least one Unicode word character (Python's
# `\w` is Unicode-aware and already covers Devanagari) or a Devanagari code
# point. Punctuation stays attached to the token; only invisible/control
# characters are removed during cleaning.
_WORD_RE = re.compile(r"[\w\u0900-\u097F]", re.UNICODE)
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)

_WHITE = "&H00FFFFFF&"
_YELLOW = "&H0000FFFF&"
# Subtle pop on the whole 2–3 word chunk: 100 → 106 → 100 over ~190ms.
_POP_PREFIX = (
    r"{\fad(30,30)\fscx100\fscy100"
    r"\t(0,70,\fscx106,\fscy106)"
    r"\t(70,190,\fscx100,\fscy100)}"
)
# Karaoke (\k) styles: the active word is gold, idle words stay white. The
# secondary colour mirrors the primary so libass's karaoke sweep never repaints
# a word mid-event — only the active word reads gold.
_ACTIVE_STYLE = r"\c" + _YELLOW + r"\2c" + _YELLOW
_IDLE_STYLE = r"\c" + _WHITE + r"\2c" + _WHITE


def align_words(script: str, words: list[dict[str, Any]],
                total_duration: float) -> list[dict[str, Any]]:
    """Guarantee usable word timings even if faster-whisper is unavailable."""
    tokens = script.split()
    if len(words) >= max(4, int(len(tokens) * 0.45)):
        return sorted(words, key=lambda w: w["start"])

    if not tokens:
        return []
    duration = max(total_duration, 1.0)
    step = duration / len(tokens)
    log.info("Synthesizing %s word timings from script", len(tokens))
    return [
        {"word": token, "start": round(i * step, 3), "end": round((i + 1) * step - 0.02, 3)}
        for i, token in enumerate(tokens)
    ]


def _clean_word(value: Any) -> str:
    """Strip invisible/control characters but keep every Unicode letter + mark."""
    text = str(value or "").translate(_ZERO_WIDTH)
    text = _CONTROL_RE.sub("", text)
    return " ".join(text.split())


def _has_word(value: str) -> bool:
    return bool(_WORD_RE.search(value or ""))


# Common word-level transliteration slips that make captions look wrong.
_CAPTION_PHRASE_FIXES = (
    (re.compile(r"\bro\s+padin\b", re.IGNORECASE), "ro padi"),
    (re.compile(r"\bro\s+padeen\b", re.IGNORECASE), "ro padi"),
    (re.compile(r"\bpadin\b", re.IGNORECASE), "padi"),
    (re.compile(r"\bpadeen\b", re.IGNORECASE), "padi"),
    (re.compile(r"\btheen\b", re.IGNORECASE), "thi"),
    (re.compile(r"\bthin\b", re.IGNORECASE), "thi"),
)


def _fix_caption_text(text: str) -> str:
    """Repair known Hinglish slips without disturbing other caption words."""
    result = str(text or "")
    for pattern, replacement in _CAPTION_PHRASE_FIXES:
        result = pattern.sub(replacement, result)
    return result


def _is_roman(value: str) -> bool:
    """True when the text has letters but no Devanagari (safe for Arial)."""
    return bool(value) and _has_word(value) and not _DEVANAGARI_RE.search(value)


def _caption_for_scene(scene: dict[str, Any]) -> str:
    """Use the exact spoken Hindi, including when stale Latin captions exist."""
    return hindi_caption(scene.get("caption"), scene.get("text"))


def _chunk_words(words: list[dict[str, Any]], max_words: int = 3) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for word in words:
        text = clean_hindi(_clean_word(word.get("word", "")))
        if not _has_word(text):
            continue
        clean = dict(word)
        clean["word"] = text
        current.append(clean)
        if len(current) >= max_words or re.search(r"[.!?।॥]$", text):
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


def _timed_words(
    text: str, start: float, end: float, max_words: int = 3
) -> list[list[dict[str, Any]]]:
    """Split `text` into 2–3 word chunks and spread them across [start, end]."""
    tokens = [_clean_word(token) for token in str(text or "").split()]
    tokens = [token for token in tokens if _has_word(token)]
    if not tokens:
        return []

    start = max(0.0, float(start))
    end = max(start + 0.20, float(end))
    step = (end - start) / len(tokens)

    words: list[dict[str, Any]] = []
    for index, token in enumerate(tokens):
        word_start = start + index * step
        word_end = start + (index + 1) * step - 0.02
        if word_end <= word_start:
            word_end = word_start + 0.05
        words.append(
            {"word": token, "start": round(word_start, 3), "end": round(word_end, 3)}
        )
    return _chunk_words(words, max_words)


def _scene_windows(
    scenes: list[dict[str, Any]],
    durations: list[float] | None,
    total_duration: float,
) -> list[tuple[float, float]]:
    """Return a `(start, end)` window per scene across the full runtime."""
    total = max(0.5, float(total_duration))
    if durations and len(durations) == len(scenes) and sum(durations) > 0:
        weights = [max(0.1, float(value)) for value in durations]
    else:
        weights = [max(3, len(str(scene.get("text", "")).split())) for scene in scenes]
    weight_total = sum(weights) or 1

    windows: list[tuple[float, float]] = []
    cursor = 0.0
    for weight in weights:
        span = total * weight / weight_total
        windows.append((cursor, cursor + span))
        cursor += span
    if windows:
        last_start, _ = windows[-1]
        windows[-1] = (last_start, max(last_start + 0.2, total))
    return windows


def _chunks_from_scenes(
    scenes: list[dict[str, Any]],
    durations: list[float] | None,
    total_duration: float,
    field: str,
    max_words: int = 3,
) -> list[list[dict[str, Any]]]:
    """Build timed chunks from a scene field (`caption` or spoken `text`)."""
    if not scenes:
        return []
    chunks: list[list[dict[str, Any]]] = []
    for scene, (start, end) in zip(scenes, _scene_windows(scenes, durations, total_duration)):
        source = _caption_for_scene(scene) if field == "caption" else scene.get(field)
        chunks.extend(_timed_words(str(source or ""), start, end, max_words=max_words))
    return chunks


def _has_roman_captions(scenes: list[dict[str, Any]] | None) -> bool:
    """True only when every non-empty scene caption is Roman (no Devanagari)."""
    if not scenes:
        return False
    saw_caption = False
    for scene in scenes:
        caption = str(scene.get("caption") or "")
        if not caption:
            continue
        if not _is_roman(caption):
            return False
        saw_caption = True
    return saw_caption


def _escape(text: str) -> str:
    text = text.replace("\\", "/").replace("{", "(").replace("}", ")")
    return re.sub(r"\s+", " ", text).strip()


def _timestamp(seconds: float) -> str:
    centiseconds = max(0, int(round(seconds * 100)))
    hours, remainder = divmod(centiseconds, 360_000)
    minutes, remainder = divmod(remainder, 6_000)
    secs, cents = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cents:02d}"


def _karaoke_text(
    chunk: list[dict[str, Any]],
    active: int,
    event_start: float = 0.0,
    event_end: float | None = None,
) -> str:
    """Render a chunk with a ``\\k`` karaoke tag on every word.

    The active word is painted gold while the rest of the chunk stays white, so
    the viewer's eye lands on exactly the syllable being spoken. The ``\\k``
    durations keep libass's karaoke clock in sync with the real word timings.
    """
    parts: list[str] = []
    for index, word in enumerate(chunk):
        text = _escape(str(word.get("word", "")))
        if not text:
            continue
        word_start = float(word.get("start", event_start) or event_start)
        word_end = float(word.get("end", word_start + 0.30) or word_start + 0.30)
        if event_end is not None:
            word_start = min(word_start, float(event_end))
            word_end = max(word_start + 0.05, min(word_end, float(event_end)))
        if index == active:
            span = max(0.05, float(event_end or word_end) - float(event_start or word_start))
            style = _ACTIVE_STYLE
        else:
            span = max(0.03, word_end - word_start)
            style = _IDLE_STYLE
        parts.append(f"{{\\k{int(round(span * 100))}{style}}}{text}")
    return " ".join(parts)


def _prepare_chunks(
    words: list[dict[str, Any]],
    scenes: list[dict[str, Any]] | None,
    durations: list[float] | None,
    total_duration: float,
    max_words: int = 3,
) -> tuple[list[list[dict[str, Any]]], str]:
    """Keep genuine Hindi word boundaries; repair Latin/sparse ASR from script."""
    spoken_count = sum(len(_caption_for_scene(s).split()) for s in scenes or [])
    valid_words = bool(words) and all(is_hindi(w.get("word")) for w in words)
    if valid_words and len(words) >= max(1, int(spoken_count * 0.70)):
        return _chunk_words(words, max_words), "Hindi word timings"
    if scenes:
        if any(not _caption_for_scene(scene) for scene in scenes):
            raise ValueError("Every scene needs Devanagari narration or captions")
        return _chunks_from_scenes(
            scenes, durations, total_duration, "caption", max_words
        ), "Hindi scene captions"
    if words:
        raise ValueError("Word timings contain non-Hindi text and no Hindi script")
    return [], "none"


def build_ass(
    words: list[dict[str, Any]],
    destination: Path,
    total_duration: float,
    config: Config = CFG,
    scenes: list[dict[str, Any]] | None = None,
    durations: list[float] | None = None,
    margin_v: int | None = None,
    font_size: int | None = None,
    alignment: int | None = None,
    max_words: int = 3,
    paper: bool = False,
) -> Path:
    """Write an ASS file with 2–3 word chunks and an active-word karaoke pop.

    `scenes` lets the builder use the writer's Devanagari `caption` field or
    fall back to the spoken scene text when Whisper produced too few words.

    `margin_v`, `font_size` and `alignment` let other renderers (the web katha)
    place the same captions lower in the frame without duplicating the style
    logic. Defaults preserve the cinematic centre-lower position. `max_words`
    controls the chunk size (the animated Short uses 2 so only 2–3 words ever
    sit on screen).
    """
    chunks, source = _prepare_chunks(
        words, scenes, durations, total_duration, max_words=max_words
    )

    font = devanagari_font(config.caption_font)
    size = int(font_size if font_size is not None else 74)
    align = int(alignment if alignment is not None else 2)
    margin = int(margin_v if margin_v is not None else 560)
    outline, shadow, ink = (0, 0, "&H00352C25&") if paper else (5, 3, _WHITE)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {config.video_width}
PlayResY: {config.video_height}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font},{size},{ink},{_YELLOW},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{outline},{shadow},{align},120,120,{margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    if not chunks:
        log.warning("No caption text available — writing an empty caption track")
        destination.write_text(head, encoding="utf-8")
        return destination

    lines: list[str] = []
    # Make every chunk's start strictly increasing so two chunks can never
    # occupy the same timestamp (a common source of stacked captions).
    starts = [max(0.0, float(chunk[0]["start"])) if chunk else 0.0 for chunk in chunks]
    previous = -1.0
    for index, start in enumerate(starts):
        if start <= previous:
            start = previous + 0.02
        starts[index] = start
        previous = start

    prev_event_end = 0.0
    for index, chunk in enumerate(chunks):
        if not chunk:
            continue
        chunk_start = max(prev_event_end, starts[index], 0.0)
        if chunk_start >= total_duration:
            continue
        next_start = starts[index + 1] if index + 1 < len(starts) else total_duration
        # Never let this chunk bleed into the next one. A 20 ms guard absorbs
        # ASS centisecond rounding so `end` always lands at or before `start`.
        guard = 0.02 if index + 1 < len(starts) else 0.0
        limit = min(total_duration, max(chunk_start, next_start - guard))
        chunk_end = min(limit, float(chunk[-1]["end"]) + 0.14)
        if chunk_end <= chunk_start + 0.04:
            chunk_end = min(limit, chunk_start + 0.12)
        if chunk_end <= chunk_start:
            continue

        cursor = chunk_start
        for position, word in enumerate(chunk):
            start = chunk_start if position == 0 else max(cursor, float(word["start"]))
            start = min(start, chunk_end)
            following = (
                float(chunk[position + 1]["start"])
                if position + 1 < len(chunk)
                else chunk_end
            )
            end = min(chunk_end, max(start + 0.10, following))
            if end <= start:
                end = min(chunk_end, start + 0.12)
            if end <= start:
                continue
            cursor = end
            prev_event_end = end

            text = _karaoke_text(chunk, position, start, end)
            if paper:
                text = text.replace(_WHITE, ink).replace(_YELLOW, "&H003152B5&")
            if not text:
                continue
            lines.append(
                f"Dialogue: 0,{_timestamp(start)},{_timestamp(end)},Caption,,0,0,0,,"
                f"{_POP_PREFIX}{text}"
            )

    if not lines:
        log.warning("No timed caption events could be built — writing head only")
        destination.write_text(head, encoding="utf-8")
        return destination

    destination.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    log.info(
        "Captions written: %s chunks from %s → %s",
        len(chunks), source, destination.name,
    )
    return destination

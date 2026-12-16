"""Headless-Chromium HTML5 + SVG motion engine (Playwright → FFmpeg).

This module replaces raw Pillow geometry for Klipr's two studio styles:

  • ``motion_graphics`` — clean off-white / dark-slate UI explainer cards with
    animated stat counters, comparison splits, step workflows, cursor clicks,
    glowing checkmarks and kinetic highlight typography.
  • ``animated_2d`` — illustrated vector katha with layered SVG chibi character
    rigs (lineart, hair locks, mukut/morpankh, sarees/dhotis, catchlights, four
    lip-sync mouths, articulated arms) over hand-built Vrindavan, Darbar,
    Panchatantra-forest and temple-verandah backdrops.

Both templates are self-contained HTML5/CSS/SVG documents. A deterministic
``window.seek(t)`` call positions every element for a given time, Chromium
screenshots that frame, and the JPEG stream is piped straight into FFmpeg with
the existing multi-speaker voiceover, score/SFX bed and ASS captions.
"""

from __future__ import annotations

import array
import base64
import gc
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from animator import (
    _ambient_bed,
    _escape_filter_path,
    _plan_shots,
    _read_amplitudes,
    _to_wav,
    build_sfx_track,
    scene_durations,
    scene_sfx_cues as _animated_scene_sfx_cues,
    template_for_scene,
)
from captions import build_ass
from config import CFG, Config
from llm import _grounded_metric_pair, _lock_scene_metrics, apply_craft_fields
from hindi import clean_hindi, hindi_caption, hindi_label, is_hindi
from media import (
    generate_scene_backdrop,
    gemini_circuit_open,
    hf_circuit_open,
    horde_backdrops_batch,
    probe_duration,
    reset_gemini_circuit,
    reset_hf_circuit,
    reset_cf_circuit,
)
from utils import run_command

log = logging.getLogger("klipr.web_renderer")

_ENGINE_DIR = Path(__file__).resolve().parent
_TEMPLATE_DIR = _ENGINE_DIR / "templates"
_KATHA_ASSET_DIR = _TEMPLATE_DIR / "katha_assets"

_KNOWN_WIDGETS = ("stat", "comparison", "steps", "metric", "typo", "tip")
_WIDGET_CYCLE = ("stat", "steps", "comparison", "metric", "typo", "tip")
_KNOWLEDGE_BACKDROPS = ("vrindavan", "darbar", "forest", "temple")

_CHARACTER_ALIASES = {
    "krishna_child": "krishna_child",
    "krishna": "krishna_child",
    "kanha": "krishna_child",
    "sage_rishi": "sage_rishi",
    "sage": "sage_rishi",
    "rishi": "sage_rishi",
    "modern_narrator": "modern_narrator",
    "narrator": "modern_narrator",
    "yashoda_maa": "yashoda_mother",
    "yashoda_mother": "yashoda_mother",
    "mother": "yashoda_mother",
    "villain": "villain",
    "villager_listener": "villager",
    "villager": "villager",
}

_METRIC_DEFAULTS: dict[str, tuple[str, str, str]] = {
    "stat": ("0%", "20%", "दर्शक"),
    "comparison": ("10%", "60%", "नतीजा"),
    "metric": ("0%", "90%", "जुड़ाव"),
}


# ---------------------------------------------------------------------------
# Asset loading
# ---------------------------------------------------------------------------
def _load_backdrops() -> dict[str, str]:
    """Read the illustrated SVG backdrops shipped in ``katha_assets``."""
    assets: dict[str, str] = {}
    if not _KATHA_ASSET_DIR.exists():
        return assets
    for path in sorted(_KATHA_ASSET_DIR.glob("*.svg")):
        try:
            # Files are shipped as bg_vrindavan.svg etc.; the template looks up
            # bare keys ("vrindavan"), so strip the prefix during load.
            name = path.stem[3:] if path.stem.startswith("bg_") else path.stem
            assets[name] = path.read_text(encoding="utf-8")
        except OSError as exc:  # pragma: no cover - filesystem guard
            log.warning("Could not read backdrop %s (%s)", path.name, exc)
    return assets


def _template_html(video_mode: str) -> str:
    name = "motion_graphics.html" if video_mode == "motion_graphics" else "katha.html"
    path = _TEMPLATE_DIR / name
    if not path.exists():
        raise RuntimeError(
            f"Web renderer template missing: {path}. Restore engine/templates/."
        )
    html = path.read_text(encoding="utf-8")
    if video_mode == "animated_2d":
        html = html.replace("/*__KLIPR_CRAFT__*/", (_TEMPLATE_DIR / "paper_craft.js").read_text(encoding="utf-8"))
    return html


# ---------------------------------------------------------------------------
# Scene / payload normalisation
# ---------------------------------------------------------------------------
def _normalise_character(scene: dict[str, Any]) -> str:
    raw = str(scene.get("character") or scene.get("template") or "").strip().lower()
    if raw in _CHARACTER_ALIASES:
        return _CHARACTER_ALIASES[raw]
    return _CHARACTER_ALIASES.get(template_for_scene(scene), "modern_narrator")


def _has_backdrop_term(haystack: str, term: str) -> bool:
    """Whole-word match for English terms so "talking" never matches "king"."""
    if term.isascii():
        return re.search(rf"\b{re.escape(term)}\b", haystack) is not None
    return term in haystack


def _infer_backdrop(scene: dict[str, Any], character: str) -> str:
    explicit = str(scene.get("backdrop") or "").strip().lower()
    if explicit in _KNOWLEDGE_BACKDROPS:
        return explicit
    haystack = " ".join(
        str(scene.get(key) or "")
        for key in ("text", "caption", "keywords", "image_prompt", "character")
    ).lower()
    if any(_has_backdrop_term(haystack, term) for term in ("krishna", "radha", "vrindavan", "gokul", "braj",
                                         "flute", "peacock", "yamuna", "वृंदावन", "कृष्ण", "राधा")):
        return "vrindavan"
    if any(_has_backdrop_term(haystack, term) for term in ("court", "king", "birbal", "akbar", "throne",
                                         "darbar", "राजा", "दरबार", "बीरबल", "अकबर")):
        return "darbar"
    if any(_has_backdrop_term(haystack, term) for term in ("forest", "animal", "lion", "jackal", "jungle",
                                         "वन", "जंगल", "शेर", "सियार")):
        return "forest"
    if character == "krishna_child":
        return "vrindavan"
    return "temple"


def _tokens(text: str) -> list[str]:
    return [token for token in str(text or "").split() if token]


_STORY_VISUAL_STYLE_WORDS = (
    "expressive faces", "warm golden light", "warm cinematic light",
    "rich storybook illustration", "cinematic lighting", "3d pixar",
    "storybook art", "storybook animation style", "no watermark", "no logo",
    "no text", "9:16", "vertical 9:16 composition", "detailed background",
)


def _short_sheet(sheet: str, limit: int = 104) -> str:
    """First cast clause or two, so the scene's action still fits under 220.

    A full sheet ("a huge proud golden lion with a dark mane …, in a lush Indian
    jungle …") eats the whole prompt budget and the action gets truncated away,
    which made every plate look like the same wide landscape. The cast identity
    keeps its opening clause and the action keeps the rest.
    """
    text = " ".join(str(sheet or "").split())
    if len(text) <= limit:
        return text
    clauses = [clause.strip() for clause in text.split(",") if clause.strip()]
    picked = ""
    for clause in clauses:
        candidate = f"{picked}, {clause}" if picked else clause
        if len(candidate) > limit:
            break
        picked = candidate
    if picked:
        return picked
    cut = text[:limit]
    return cut.rsplit(" ", 1)[0] if " " in cut else cut


def _compact_visual(visual: str, limit: int = 96) -> str:
    """Scene action without the art-direction boilerplate (added once later)."""
    clauses = [clause.strip() for clause in str(visual or "").split(",") if clause.strip()]
    kept: list[str] = []
    for clause in clauses:
        low = clause.lower()
        if any(word in low for word in _STORY_VISUAL_STYLE_WORDS):
            continue
        kept.append(clause)
        if len(", ".join(kept)) >= limit:
            break
    text = ", ".join(kept) or " ".join(str(visual or "").split())
    return text[:limit]


def _environment_prompt(scene: dict[str, Any], character_sheet: str = "") -> str:
    """Build the full illustrated story frame for one scene.

    Order matters because the media cascade caps the final prompt at 220
    characters: short cast identity → this beat's action → only unusual lighting.
    The shared Pixar/storybook art direction is appended once by
    ``generate_scene_backdrop`` so it can never truncate the action away.
    Environment-only fallbacks are used when a scene has no visual prompt at all,
    so the provider never paints a random human portrait.
    """
    character = _normalise_character(scene)
    backdrop = _infer_backdrop(scene, character)
    place = _ENVIRONMENT_PLACES.get(backdrop, _ENVIRONMENT_PLACES["temple"])
    light = _scene_light(scene)
    visual = " ".join(
        str(scene.get("visual_prompt") or scene.get("image_prompt") or "").split()
    )
    sheet = " ".join(str(character_sheet or scene.get("character_sheet") or "").split())
    parts = [_short_sheet(sheet), _compact_visual(visual) if visual else place]
    if light and light != "warm golden lighting":
        parts.append(light)
    return ", ".join(part for part in parts if part)


_ENVIRONMENT_PLACES = {
    "vrindavan": (
        "Vrindavan courtyard with kadamba trees, a stone shrine, "
        "hanging marigold garlands and a quiet river"
    ),
    "darbar": (
        "royal palace hall with carved sandstone pillars, scalloped arches "
        "and a raised throne"
    ),
    "forest": "forest clearing with tall sal trees, ferns and shafts of sunlight",
    "temple": "temple verandah with stone pillars, brass lamps and marigold garlands",
}


_MOOD_LIGHT_PROMPT = {
    "golden_morning": "warm golden morning light",
    "tense_crimson": "tense crimson firelight and deep shadows",
    "mystic_moonlight": "cool mystic moonlight with silver haze",
    "victory_sunburst": "radiant victory sunburst breaking through clouds",
}
_ANIMATED_CAMERA_MOTIONS = (
    "push_in", "pull_back", "pan_left", "pan_right", "shake_impact", "float_drift"
)
_ANIMATED_MOOD_LIGHTS = tuple(_MOOD_LIGHT_PROMPT)


def _scene_camera_motion(scene: dict[str, Any], shot: str = "wide") -> str:
    """Camera move for one beat, derived from the shot when the writer omits it."""
    raw = str(scene.get("camera_motion") or "").strip().lower()
    if raw in _ANIMATED_CAMERA_MOTIONS:
        return raw
    if str(scene.get("sfx") or "").strip().lower() in ("roar", "splash"):
        return "shake_impact"
    return {
        "wide": "float_drift",
        "medium": "push_in",
        "hero": "push_in",
        "hero_closeup": "push_in",
        "ots_speaker": "pan_right",
        "ots_listener": "pan_left",
        "ots_krishna": "pan_right",
    }.get(shot, "float_drift")


def _light_terms(scene: dict[str, Any]) -> str:
    return " ".join(
        str(scene.get(key) or "") for key in ("text", "caption", "keywords", "visual_prompt")
    ).lower()


def _scene_mood_light(scene: dict[str, Any]) -> str:
    """Continuity light colour: explicit tag first, then story words."""
    raw = str(scene.get("mood_light") or "").strip().lower()
    if raw in _ANIMATED_MOOD_LIGHTS:
        return raw
    haystack = _light_terms(scene)
    if any(
        term in haystack
        for term in ("night", "moon", "moonlit", "रात में", "रात को", "रात थी", "चाँद", "तारे")
    ):
        return "mystic_moonlight"
    if any(term in haystack for term in ("anger", "danger", "fire", "गुस्सा", "खतरा", "आग")):
        return "tense_crimson"
    if any(
        term in haystack
        for term in ("victory", "won", "जीत", "celebrat", "खुशी", "हर्ष", "mubarak")
    ):
        return "victory_sunburst"
    return "golden_morning"


def _scene_light(scene: dict[str, Any]) -> str:
    """Pick safe lighting: an explicit mood_light tag wins, else time-of-day words."""
    explicit = str(scene.get("mood_light") or "").strip().lower()
    if explicit in _MOOD_LIGHT_PROMPT:
        return _MOOD_LIGHT_PROMPT[explicit]
    haystack = _light_terms(scene)
    if any(
        term in haystack
        for term in ("night", "moon", "moonlit", "रात में", "रात को", "रात थी", "चाँद", "तारे")
    ):
        return "moonlit night lighting"
    if any(term in haystack for term in ("dawn", "sunrise", "सुबह", "भोर")):
        return "soft dawn light"
    if any(term in haystack for term in ("rain", "storm", "बारिश", "तूफ़ान")):
        return "rain-washed dramatic light"
    if any(term in haystack for term in ("evening", "dusk", "शाम", "संध्या")):
        return "golden dusk light"
    return "warm golden lighting"


def _environment_prompt(scene: dict[str, Any], character_sheet: str = "") -> str:
    """Build the full illustrated story frame for one scene.

    Order matters because the media cascade caps the final prompt at 220
    characters: short cast identity → this beat's action → only unusual lighting.
    The shared Pixar/storybook art direction is appended once by
    ``generate_scene_backdrop`` so it can never truncate the action away.
    """
    character = _normalise_character(scene)
    backdrop = _infer_backdrop(scene, character)
    place = _ENVIRONMENT_PLACES.get(backdrop, _ENVIRONMENT_PLACES["temple"])
    light = _scene_light(scene)
    visual = " ".join(
        str(scene.get("visual_prompt") or scene.get("image_prompt") or "").split()
    )
    sheet = " ".join(str(character_sheet or scene.get("character_sheet") or "").split())
    parts = [_short_sheet(sheet), _compact_visual(visual) if visual else place]
    if light and light != "warm golden lighting":
        parts.append(light)
    return ", ".join(part for part in parts if part)


def _storybook_seed(scenes: list[dict[str, Any]]) -> int:
    story_key = " ".join(
        str(scene.get("text") or scene.get("caption") or scene.get("keywords") or "")
        for scene in scenes
    )
    digest = hashlib.sha256(story_key.encode("utf-8")).hexdigest()
    return 111 + int(digest[:8], 16) % 8_000


def _image_data_uri(path: Path) -> str:
    """Return a warm, depth-of-field-graded plate as a JPEG data URI.

    The blur/grade used to be a per-frame CSS filter, which forced a software
    repaint of the whole backdrop on every screenshot. Baking it into the plate
    once keeps the depth-of-field look while making capture ~2x faster.
    """
    try:
        from PIL import Image, ImageEnhance, ImageFilter

        with Image.open(path) as image:
            # Only a whisper of blur: the plate now contains the story's
            # characters, so faces must stay readable. The warming grade keeps
            # the illustrated palette on-model without a per-frame CSS filter.
            graded = image.convert("RGB").filter(ImageFilter.GaussianBlur(0.6))
            graded = ImageEnhance.Color(graded).enhance(1.06)
            warm = Image.new("RGB", graded.size, (255, 205, 140))
            graded = Image.blend(graded, warm, 0.05)
            graded = ImageEnhance.Brightness(graded).enhance(1.02)
            buffer = io.BytesIO()
            graded.save(buffer, format="JPEG", quality=90)
        payload = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{payload}"
    except Exception as exc:  # Pillow missing or a corrupt plate: send it raw
        log.debug("Could not grade backdrop %s (%s)", path.name, exc)
    suffix = path.suffix.lower()
    mime = "image/png" if suffix == ".png" else "image/webp" if suffix == ".webp" else "image/jpeg"
    payload = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{payload}"


def _image_provider_available(config: Config) -> bool:
    """True when at least one free image provider is configured."""
    if str(getattr(config, "gemini_api_key", "") or "").strip():
        return True
    if str(getattr(config, "pollinations_base_url", "") or "").strip():
        return True
    if str(getattr(config, "hf_token", "") or "").strip():
        return True
    if getattr(config, "horde_enabled", False):
        return True
    return bool(
        str(getattr(config, "cf_account_id", "") or "").strip()
        and str(getattr(config, "cf_api_token", "") or "").strip()
    )


def _storybook_backgrounds(
    scenes: list[dict[str, Any]],
    workdir: Path,
    config: Config,
) -> dict[int, str]:
    """Generate one story-illustrated AI frame per scene.

    Fast providers (Hugging Face / Cloudflare / Pollinations) are tried in
    parallel, then every scene still missing a plate is queued on AI Horde at
    once and polled against one shared deadline. A scene that never lands a plate
    simply keeps the illustrated SVG cast — one provider failure never blanks the
    whole story. A scene never reuses another scene's plate, so a rate-limited
    provider can't leave a mismatched character behind. Successful plates are
    cached on disk by prompt so repeat renders stay identical.
    """
    if not scenes or not getattr(config, "web_ai_backdrops", False):
        return {}
    if not _image_provider_available(config):
        return {}

    # A terminal provider failure is per-run, not per-process: re-arm both
    # circuits so the next story render gets one fresh attempt each.
    reset_gemini_circuit()
    reset_hf_circuit()
    reset_cf_circuit()

    character_sheet = next(
        (
            str(scene.get("character_sheet") or "").strip()
            for scene in scenes
            if str(scene.get("character_sheet") or "").strip()
        ),
        "",
    )
    seed = _storybook_seed(scenes)
    timeout = max(3, int(getattr(config, "web_ai_timeout", 9) or 9))
    cache_dir = _ENGINE_DIR / ".cache" / "storybook"
    folder = workdir / "ai_storybook"
    folder.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    backgrounds: dict[int, str] = {}
    pending: list[tuple[int, str, str]] = []

    def _remember(index: int, key: str, source: Path) -> None:
        try:
            backgrounds[index] = _image_data_uri(source)
        except OSError as exc:
            log.warning("Could not read storybook plate %s (%s)", index, exc)

    def _cache(index: int, key: str, fetched: Path) -> None:
        cached = cache_dir / f"{key}{fetched.suffix or '.jpg'}"
        try:
            shutil.copy2(fetched, cached)
            _remember(index, key, cached)
        except OSError:
            _remember(index, key, fetched)

    for index, scene in enumerate(scenes):
        prompt = _environment_prompt(scene, character_sheet)
        key = hashlib.sha256(f"{prompt}|{seed}|{index}".encode("utf-8")).hexdigest()[:24]
        source: Path | None = next(
            (path for path in cache_dir.glob(f"{key}.*") if path.is_file()), None
        )
        if source is not None:
            _remember(index, key, source)
        else:
            pending.append((index, prompt, key))

    if pending:
        # Phase 1 — fast providers in parallel; AI Horde is deliberately excluded
        # here so ten queued jobs don't serialise behind four thread slots.
        # Cloudflare is first, followed by Gemini and Hugging Face; any
        # provider whose circuit is open is dropped from the list, so a terminal
        # failure costs one request instead of one per scene.
        def _fast(
            item: tuple[int, str, str],
        ) -> tuple[tuple[int, str, str], Path | None]:
            index, prompt, _key = item
            fast = ["cloudflare", "pollinations"]
            if not hf_circuit_open():
                fast.insert(0, "huggingface")
            if not gemini_circuit_open():
                fast.insert(0, "gemini")
            try:
                fetched = generate_scene_backdrop(
                    prompt,
                    folder,
                    index,
                    config,
                    seed=seed,
                    timeout=timeout,
                    providers=tuple(fast),
                )
            except Exception as exc:  # provider quirks must never abort a render
                log.warning("Fast backdrop %s failed: %s", index, exc)
                fetched = None
            return item, fetched

        workers = max(1, min(4, len(pending)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_fast, pending))

        leftovers: list[tuple[int, str, str]] = []
        for (index, prompt, key), fetched in results:
            if fetched is None:
                leftovers.append((index, prompt, key))
            else:
                _cache(index, key, fetched)

        # Phase 2 — one shared AI Horde queue for every remaining scene.
        if leftovers and getattr(config, "horde_enabled", False):
            log.info(
                "Queuing %s scene(s) on AI Horde (shared poll budget %.0fs)",
                len(leftovers),
                float(getattr(config, "horde_batch_timeout", 900) or 900),
            )
            plates = horde_backdrops_batch(
                {index: prompt for index, prompt, _key in leftovers},
                folder,
                config,
                seed=seed,
            )
            if plates:
                log.info(
                    "AI Horde delivered %s/%s queued scenes",
                    len(plates),
                    len(leftovers),
                )
            else:
                log.warning(
                    "AI Horde delivered no plates — those scenes use the "
                    "illustrated SVG cast"
                )
            for index, _prompt, key in leftovers:
                fetched = plates.get(index)
                if fetched is None:
                    continue
                _cache(index, key, fetched)

    if backgrounds:
        log.info(
            "AI story frames: %s/%s scenes (others use the illustrated SVG cast)",
            len(backgrounds),
            len(scenes),
        )
    else:
        log.info(
            "No AI scene available — every scene uses the illustrated SVG cast"
        )
    return backgrounds


def _caption_tokens(
    scene: dict[str, Any],
    words: list[dict[str, Any]],
    start: float,
    end: float,
) -> list[dict[str, Any]]:
    """Give every caption token a real start/end so highlights hit word boundaries."""
    tokens = _tokens(hindi_caption(scene.get("caption"), scene.get("text")))
    if not tokens:
        return []
    span = max(0.05, end - start)
    spoken = [
        word
        for word in words
        if start - 0.05 <= (float(word.get("start", 0)) + float(word.get("end", 0))) / 2 <= end + 0.05
    ]
    result: list[dict[str, Any]] = []
    for index, token in enumerate(tokens):
        if spoken:
            source = spoken[min(len(spoken) - 1, int(index * len(spoken) / len(tokens)))]
            token_start = float(source.get("start", start))
            token_end = float(source.get("end", token_start + 0.2))
        else:
            token_start = start + span * index / len(tokens)
            token_end = start + span * (index + 1) / len(tokens)
        result.append(
            {
                "w": token,
                "start": round(max(start, token_start), 3),
                "end": round(min(end, max(token_start + 0.05, token_end)), 3),
            }
        )
    return result


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are",
    "was", "were", "has", "have", "had", "its", "it's", "into", "over", "than",
    "then", "them", "they", "will", "can", "not", "but", "all", "our", "out",
    "one", "two", "how", "why", "what", "when", "who", "a", "an", "of", "to",
    "in", "on", "at", "is", "as", "by", "or", "be", "we", "it", "so", "up",
}


def _clean_token(value: str) -> str:
    return "".join(ch for ch in str(value).lower() if ch.isalnum() or "\u0900" <= ch <= "\u097f")


def _pick_highlights(scene: dict[str, Any], tokens: list[dict[str, Any]]) -> list[str]:
    """Return highlight words that actually exist in the rendered caption."""
    raw = scene.get("highlight_words")
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.replace("|", ",").replace(";", ",").split(",")]
    values = [str(item).strip() for item in (raw or []) if str(item).strip()]
    token_words = [str(token["w"]) for token in tokens]
    cleaned = {_clean_token(word): word for word in token_words}

    picked: list[str] = []
    for value in values:
        key = _clean_token(value)
        if not key:
            continue
        if key in cleaned and cleaned[key] not in picked:
            picked.append(cleaned[key])
            continue
        for token_key, original in cleaned.items():
            if len(key) > 3 and (key in token_key or token_key in key) and original not in picked:
                picked.append(original)
                break
    if picked:
        return picked[:4]

    ranked = sorted(
        token_words,
        key=lambda word: (-len(_clean_token(word)) if _clean_token(word) not in _STOPWORDS else 999),
    )
    fallback: list[str] = []
    for word in ranked:
        if _clean_token(word) in _STOPWORDS or len(_clean_token(word)) < 4:
            continue
        if word not in fallback:
            fallback.append(word)
        if len(fallback) >= 2:
            break
    return fallback


def _short_card_body(scene: dict[str, Any], widget: str, metric_label: str) -> str:
    """3–6 word in-card label. Never the spoken caption (that lives at the bottom)."""
    fallback = {
        "stat": "छोटी शुरुआत, बड़ा बदलाव",
        "steps": "तीन आसान कदम",
        "comparison": "पुराना बनाम नया",
        "metric": "भरोसा बढ़ता है",
        "typo": "एक बड़ी सोच",
        "tip": "आज ही शुरू करो",
    }.get(widget, "आसान तरीका")
    candidate = str(scene.get("card_body") or scene.get("step_label") or "").strip()
    if not candidate and metric_label:
        candidate = f"{metric_label} में बढ़ोतरी"
    words = " ".join(candidate.split()).split()
    if not words:
        return fallback
    # Keep it punchy: 3–6 words, no full sentences.
    return " ".join(words[:6])


def _motion_fields(scene: dict[str, Any], index: int, tokens: list[dict[str, Any]]) -> dict[str, Any]:
    widget = str(scene.get("widget_type") or scene.get("widget") or "").strip().lower()
    if widget not in _KNOWN_WIDGETS:
        widget = _WIDGET_CYCLE[index % len(_WIDGET_CYCLE)]

    from_default, to_default, label_default = _METRIC_DEFAULTS.get(
        widget, ("", "", "बढ़त")
    )
    metric_from = str(scene.get("metric_from") or from_default or "")
    metric_to = str(scene.get("metric_to") or to_default or metric_from or "")
    metric_from, metric_to = _grounded_metric_pair(
        metric_from, metric_to, from_default, to_default
    )
    metric_label = str(scene.get("metric_label") or label_default or "")

    step_label = str(scene.get("step_label") or "").strip()
    steps_raw = scene.get("steps")
    if isinstance(steps_raw, str):
        steps_raw = [part.strip() for part in steps_raw.split("|") if part.strip()]
    steps = [str(item).strip() for item in (steps_raw or []) if str(item).strip()]
    if widget == "steps" and not steps:
        first = step_label or "ध्यान खींचो"
        steps = [first, "भरोसा बनाओ", "साफ़ कदम बताओ"]

    highlights = _pick_highlights(scene, tokens)
    # Enforce spoken-number lock in the render payload too.
    locked = dict(scene)
    locked["widget_type"] = widget
    _lock_scene_metrics(locked)
    metric_from = str(locked.get("metric_from") or metric_from)
    metric_to = str(locked.get("metric_to") or metric_to)
    return {
        "widget_type": widget,
        "metric_from": metric_from,
        "metric_to": metric_to,
        "metric_label": metric_label,
        "step_label": step_label,
        "card_body": _short_card_body(scene, widget, metric_label),
        "steps": steps[:3],
        "highlight_words": highlights,
        "badge": str(scene.get("badge") or "").strip(),
        "sfx_cue": str(scene.get("sfx_cue") or "").strip(),
    }


def _build_payload(
    scenes: list[dict[str, Any]],
    words: list[dict[str, Any]],
    amplitudes: list[float],
    fps: int,
    total: float,
    video_mode: str,
    assets: dict[str, str],
    ai_backdrops: dict[int, str] | None = None,
) -> dict[str, Any]:
    scenes = [dict(scene) for scene in scenes]
    if video_mode == "animated_2d":
        apply_craft_fields(scenes)
    durations = scene_durations(scenes, total)
    shots, _cosmic = _plan_shots(scenes)
    start = 0.0
    payload_scenes: list[dict[str, Any]] = []
    for index, scene in enumerate(scenes):
        end = start + (durations[index] if index < len(durations) else total - start)
        tokens = _caption_tokens(scene, words, start, end)
        character = _normalise_character(scene)
        shot = shots[index] if index < len(shots) else "ots_listener"
        if shot == "ots_krishna":
            shot = "ots_speaker"
        entry: dict[str, Any] = {
            "index": index,
            "start": round(start, 3),
            "end": round(end, 3),
            "text": scene.get("text") or "",
            "caption": scene.get("caption") or "",
            # The bottom ASS track is the single on-screen subtitle. Blanking
            # the chapter line stops the template from printing a second small
            # Hindi copy of the same sentence above it.
            "chapter": "",
            "keywords": scene.get("keywords") or "",
            "character": character,
            "backdrop": _infer_backdrop(scene, character),
            "visual_prompt": scene.get("visual_prompt") or scene.get("image_prompt") or "",
            "character_sheet": scene.get("character_sheet") or "",
            "keywords": scene.get("keywords") or "",
            "shot_type": shot,
            "camera_motion": _scene_camera_motion(scene, shot),
            "mood_light": _scene_mood_light(scene),
            "speaker": str(scene.get("speaker") or "narrator").strip().lower(),
            "emotion": str(scene.get("emotion") or "curious").strip().lower(),
            "gesture": str(scene.get("gesture") or "open_palms_explain").strip().lower(),
            "sfx": str(scene.get("sfx") or "whoosh").strip().lower(),
            "tokens": tokens,
        }
        if video_mode == "motion_graphics":
            entry.update(_motion_fields(scene, index, tokens))
            for key in ("metric_label", "step_label", "card_body", "badge"):
                entry[key] = hindi_label(entry.get(key), "नई सोच")
            entry["steps"] = [hindi_label(value, "अगला कदम") for value in entry.get("steps") or []]
            entry["highlight_words"] = [w for w in entry.get("highlight_words") or [] if is_hindi(w)]
        else:
            entry.update({key: scene.get(key) for key in ("badge", "stage", "cast", "prop")})
        payload_scenes.append(entry)
        start = end

    return {
        "scenes": payload_scenes,
        "words": [
            {
                "word": clean_hindi(word.get("word")),
                "start": round(float(word.get("start", 0)), 3),
                "end": round(float(word.get("end", 0)), 3),
            }
            for word in words
        ],
        "amplitudes": [round(float(value), 4) for value in amplitudes],
        "fps": fps,
        "duration": round(total, 3),
        "assets": assets if video_mode == "animated_2d" else {},
        "ai_backdrops": ai_backdrops if video_mode == "animated_2d" else {},
        "visual_style": "paper_craft",
    }


# ---------------------------------------------------------------------------
# Procedural UI SFX for motion graphics
# ---------------------------------------------------------------------------
def _write_ui_sfx(path: Path, total: float, cues: list[tuple[float, str]]) -> Path | None:
    """Write crisp pop / click / whoosh / thud cues as a 44.1 kHz mono WAV."""
    rate = 44100
    frames = max(1, int(total * rate) + 1)
    buffer = array.array("f", [0.0]) * frames
    rng = random.Random(7)

    def add(start: float, kind: str) -> None:
        offset = int(max(0.0, start) * rate)
        if offset >= frames:
            return
        if kind == "thud":
            duration, peak = 0.18, 0.82
            length = int(duration * rate)
            for i in range(length):
                u = i / rate
                value = math.sin(2 * math.pi * 72 * u) * math.exp(-u * 20)
                index = offset + i
                if index < frames:
                    buffer[index] += peak * value
        elif kind == "whoosh":
            duration, peak = 0.30, 0.52
            length = int(duration * rate)
            low = 0.0
            for i in range(length):
                u = i / rate
                white = rng.random() * 2 - 1
                low = low * 0.72 + white * 0.28
                env = (u / duration) ** 0.5 * (1 - u / duration) ** 1.3
                index = offset + i
                if index < frames:
                    buffer[index] += peak * low * env * 2.6
        elif kind == "pop":
            duration, peak = 0.13, 0.66
            length = int(duration * rate)
            for i in range(length):
                u = i / rate
                freq = 510 + 540 * (u / duration)
                value = math.sin(2 * math.pi * freq * u) * math.exp(-u * 25)
                index = offset + i
                if index < frames:
                    buffer[index] += peak * value
        elif kind in {"ding", "chime"}:
            length = int(.55 * rate)
            for i in range(min(length, frames - offset)):
                u = i / rate
                buffer[offset+i] += .30 * (math.sin(2*math.pi*880*u) + .45*math.sin(2*math.pi*1320*u)) * math.exp(-u*8)
        elif kind in {"suspense", "roar", "splash"}:
            length = int(.65 * rate)
            for i in range(min(length, frames - offset)):
                u = i / rate
                freq = 75 if kind == "roar" else 190 + u * 420
                value = math.sin(2*math.pi*freq*u) * math.exp(-u*5)
                if kind == "splash":
                    value += (rng.random()*2-1)*math.exp(-u*8)
                buffer[offset+i] += .27 * value
        else:  # click
            duration, peak = 0.04, 0.58
            length = int(duration * rate)
            for i in range(length):
                u = i / rate
                value = math.sin(2 * math.pi * 2300 * u) * math.exp(-u * 150)
                value += 0.35 * (rng.random() * 2 - 1) * math.exp(-u * 220)
                index = offset + i
                if index < frames:
                    buffer[index] += peak * value

    for cue_time, cue_kind in cues:
        add(cue_time, cue_kind)

    peak = max((abs(value) for value in buffer), default=0.0)
    scale = 0.82 / peak if peak > 0.82 else 1.0
    try:
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            pcm = array.array(
                "h", (int(max(-1.0, min(1.0, value * scale)) * 32767) for value in buffer)
            )
            handle.writeframes(pcm.tobytes())
    except OSError as exc:  # pragma: no cover - filesystem guard
        log.warning("Could not write UI SFX (%s)", exc)
        return None
    return path


def _ui_cues(
    scenes: list[dict[str, Any]], durations: list[float], total: float
) -> list[tuple[float, str]]:
    cues: list[tuple[float, str]] = []
    start = 0.0
    for index, duration in enumerate(durations):
        if start > 0.25:
            cues.extend(
                [
                    (start + 0.02, "thud"),
                    (start + 0.14, "whoosh"),
                    (start + min(0.75, duration * 0.4), "pop"),
                    (start + min(1.45, duration * 0.68), "click"),
                ]
            )
        if str(scenes[index].get("widget_type") or "").lower() == "steps":
            cues.append((start + duration * 0.32, "click"))
            cues.append((start + duration * 0.64, "click"))
        start += duration
    return [
        (round(time, 3), kind)
        for time, kind in cues
        if 0.3 < time < max(0.6, total - 0.35)
    ]


def _mix_bed_with_sfx(
    workdir: Path, bed_path: Path, sfx_path: Path, config: Config,
    sfx_volume: float = 1.0, name: str = "bed_with_sfx.wav",
) -> Path | None:
    target = workdir / name
    gain = max(0.05, min(1.0, float(sfx_volume or 1.0)))
    try:
        run_command(
            [
                config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(bed_path), "-i", str(sfx_path),
                "-filter_complex",
                f"[1:a]volume={gain:.3f}[s];"
                "[0:a][s]amix=inputs=2:duration=first:normalize=0,"
                "alimiter=limit=0.92[a]",
                "-map", "[a]", "-c:a", "pcm_s16le", str(target),
            ],
            timeout=120,
        )
    except Exception as exc:  # pragma: no cover - FFmpeg build differences
        log.warning("Could not mix SFX (%s) — using the score bed alone", exc)
        return bed_path
    return target if target.exists() and target.stat().st_size > 2_000 else bed_path


# ---------------------------------------------------------------------------
# Frame capture
# ---------------------------------------------------------------------------
def _require_playwright() -> Any:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - optional runtime
        raise RuntimeError(
            "Playwright is required for the web motion engine. Run: "
            "pip install -r engine/requirements.txt && python -m playwright install chromium"
        ) from exc
    return sync_playwright


_BROWSER_ARGS = [
    "--disable-gpu",
    "--hide-scrollbars",
    "--force-color-profile=srgb",
    "--disable-dev-shm-usage",
    "--font-render-hinting=none",
]

# Render's 512MB tier needs a single renderer, no sandbox and a hard JS heap cap.
_LOW_MEMORY_BROWSER_EXTRA_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=128",
]

# Low-memory cloud captures go to disk in small JPEGs and encode after Chromium
# is gone. These stay deliberately below the desktop defaults.
_LOW_MEMORY_FPS = 18
_LOW_MEMORY_JPEG_QUALITY = 82
_GC_FRAME_INTERVAL = 24
_FRAME_DIR_PREFIX = "klipr_frames_"


def _browser_args(config: Config) -> list[str]:
    """Flags for this render only; never mutate the global default list."""
    args = list(_BROWSER_ARGS)
    if getattr(config, "low_memory_mode", False):
        for flag in _LOW_MEMORY_BROWSER_EXTRA_ARGS:
            if flag not in args:
                args.append(flag)
    return args


def _capture_shard(
    html: str,
    payload: dict[str, Any],
    indices: list[int],
    fps: int,
    quality: int,
    stage_scale: float,
    viewport: tuple[int, int],
    browser_args: list[str] | None = None,
    on_frame: Callable[[int, bytes], None] | None = None,
) -> list[tuple[int, bytes]]:
    """Capture one contiguous run of frames in its own Chromium instance.

    ``on_frame`` streams each JPEG to FFmpeg immediately. Low-memory cloud
    renders use it so a 50 s Short never holds ~1,000 frames in RAM.
    """
    sync_playwright = _require_playwright()
    frames: list[tuple[int, bytes]] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=list(browser_args or _BROWSER_ARGS)
        )
        try:
            context = browser.new_context(
                viewport={"width": viewport[0], "height": viewport[1]},
                device_scale_factor=1,
            )
            page = context.new_page()
            page.set_default_timeout(120000)
            page.set_content(html, wait_until="load")
            if stage_scale != 1.0:
                # Templates are authored at 1080x1920 (#stage); scale that canvas
                # into the smaller capture viewport so nothing is clipped.
                page.add_style_tag(
                    content=(
                        "#stage { transform: scale("
                        f"{stage_scale:.6f}); transform-origin: top left; }}"
                    )
                )
            page.evaluate("data => window.__kliprInit(data)", payload)
            if page.evaluate("typeof window.__kliprFrame === 'function'"):
                # Canvas encodes the already-composited frame directly. Avoid
                # screenshot/layout/compositor synchronization for every frame.
                for start in range(0, len(indices), 12):
                    batch = indices[start:start + 12]
                    images = page.evaluate(
                        "d => d.indices.map(i => window.__kliprFrame(i/d.fps,d.quality))",
                        {"indices": batch, "fps": fps, "quality": quality / 100},
                    )
                    for index, image in zip(batch, images):
                        shot = base64.b64decode(image)
                        if on_frame is not None:
                            on_frame(index, shot)
                        else:
                            frames.append((index, shot))
                context.close()
                return frames
            page.wait_for_timeout(120)
            # Decode every AI plate once up front. A screenshot taken while a
            # plate is still decoding shows the bare gradient — the empty
            # background this renderer exists to fix.
            page.evaluate(
                """async (data) => {
                  const uris = Object.values(data.ai_backdrops || {}).filter(Boolean);
                  await Promise.all(uris.map((uri) => new Promise((done) => {
                    const img = new Image();
                    const settle = () => (img.decode ? img.decode().then(done, done) : done());
                    img.onload = settle;
                    img.onerror = done;
                    img.src = uri;
                  })));
                }""",
                payload,
            )
            # A plate is only injected on a scene boundary, so only those frames
            # (plus each shard's first frame) need the decode guard. Checking
            # every frame cost ~2.7s per 144-frame capture.
            # ±1 frame because frame→scene rounding can land the switch either
            # side of the nominal start time.
            scene_starts = {
                max(0, round(float(scene.get("start") or 0.0) * fps)) + offset
                for scene in payload.get("scenes", [])
                for offset in (-1, 0, 1)
            }
            guard = {index for index in indices if index in scene_starts}
            if indices:
                guard.add(indices[0])
            for index in indices:
                page.evaluate("t => window.seek(t)", index / fps)
                if index in guard:
                    try:
                        page.wait_for_function(
                            """() => {
                              const img = document.querySelector('#bgPlate img');
                              return !img || (img.complete && img.naturalWidth > 0);
                            }""",
                            timeout=5000,
                        )
                    except Exception as exc:  # a broken plate must not abort the clip
                        log.warning(
                            "Backdrop decode wait failed at frame %s (%s) — "
                            "capturing anyway",
                            index,
                            exc,
                        )
                shot = page.screenshot(type="jpeg", quality=quality)
                if on_frame is not None:
                    on_frame(index, shot)
                else:
                    frames.append((index, shot))
            context.close()
        finally:
            browser.close()
    return frames


def _capture_frames(
    html: str,
    payload: dict[str, Any],
    frames: int,
    fps: int,
    quality: int,
    stage_scale: float,
    viewport: tuple[int, int],
    workers: int,
    browser_args: list[str] | None = None,
    on_frame: Callable[[int, bytes], None] | None = None,
) -> list[bytes]:
    """Capture all frames, sharded across Chromium instances for CPU parallelism.

    A single headless page screenshots at roughly 80–100 ms per 720x1280 frame;
    four workers bring a 6 s / 144-frame capture down to ~8 s, which is the main
    lever behind the 12 min → ~45 s render time.
    """
    workers = max(1, min(workers, frames))
    if workers == 1:
        shards = [list(range(frames))]
    else:
        size = math.ceil(frames / workers)
        shards = [list(range(start, min(frames, start + size))) for start in range(0, frames, size)]
        shards = [shard for shard in shards if shard][:workers]
    if on_frame is not None and workers == 1:
        _capture_shard(
            html, payload, shards[0], fps, quality, stage_scale, viewport,
            browser_args, on_frame,
        )
        return []
    results: list[list[tuple[int, bytes]]] = []
    if len(shards) == 1:
        results = [
            _capture_shard(
                html, payload, shards[0], fps, quality, stage_scale, viewport,
                browser_args,
            )
        ]
    else:
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            futures = [
                pool.submit(
                    _capture_shard,
                    html,
                    payload,
                    shard,
                    fps,
                    quality,
                    stage_scale,
                    viewport,
                    browser_args,
                )
                for shard in shards
            ]
            results = [future.result() for future in futures]
    ordered: list[bytes | None] = [None] * frames
    for part in results:
        for index, shot in part:
            if 0 <= index < frames:
                ordered[index] = shot
    if any(shot is None for shot in ordered):
        raise RuntimeError("Frame capture missed one or more frames")
    return [shot for shot in ordered if shot is not None]


def _capture_frames_to_disk(
    html: str,
    payload: dict[str, Any],
    frames: int,
    fps: int,
    quality: int,
    stage_scale: float,
    viewport: tuple[int, int],
    browser_args: list[str] | None,
    frame_dir: Path,
) -> int:
    """Phase A: capture JPEGs to disk, then release every browser resource.

    This never keeps a frame list in Python. Each JPEG is written immediately,
    and the page, context, browser and Playwright driver are all closed before
    the function returns so FFmpeg can start with an empty Python heap.
    """
    frame_dir = Path(frame_dir)
    frame_dir.mkdir(parents=True, exist_ok=True)
    sync_playwright = _require_playwright()
    playwright: Any | None = None
    browser: Any | None = None
    context: Any | None = None
    page: Any | None = None
    written = 0

    def save(index: int, shot: bytes) -> None:
        nonlocal written
        (frame_dir / f"frame_{index:06d}.jpg").write_bytes(shot)
        written += 1

    try:
        # `_require_playwright()` returns the sync_playwright factory, not a
        # manager instance; start() lives on the object it creates.
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(
            headless=True, args=list(browser_args or _BROWSER_ARGS)
        )
        context = browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]},
            device_scale_factor=1,
        )
        page = context.new_page()
        page.set_default_timeout(120000)
        page.set_content(html, wait_until="load")
        if stage_scale != 1.0:
            page.add_style_tag(
                content=(
                    "#stage { transform: scale("
                    f"{stage_scale:.6f}); transform-origin: top left; }}"
                )
            )
        page.evaluate("data => window.__kliprInit(data)", payload)
        if page.evaluate("typeof window.__kliprFrame === 'function'"):
            for start in range(0, frames, 12):
                batch = list(range(start, min(frames, start + 12)))
                images = page.evaluate(
                    "d => d.indices.map(i => window.__kliprFrame(i/d.fps,d.quality))",
                    {"indices": batch, "fps": fps, "quality": quality / 100},
                )
                for index, image in zip(batch, images):
                    save(index, base64.b64decode(image))
                gc.collect()
        else:
            page.wait_for_timeout(120)
            # Decode AI plates up front so no captured frame shows a blank stage.
            page.evaluate(
                """async (data) => {
                  const uris = Object.values(data.ai_backdrops || {}).filter(Boolean);
                  await Promise.all(uris.map((uri) => new Promise((done) => {
                    const img = new Image();
                    const settle = () => (img.decode ? img.decode().then(done, done) : done());
                    img.onload = settle;
                    img.onerror = done;
                    img.src = uri;
                  })));
                }""",
                payload,
            )
            scene_starts = {
                max(0, round(float(scene.get("start") or 0.0) * fps)) + offset
                for scene in payload.get("scenes", [])
                for offset in (-1, 0, 1)
            }
            for index in range(frames):
                page.evaluate("t => window.seek(t)", index / fps)
                if index in scene_starts or index == 0:
                    try:
                        page.wait_for_function(
                            """() => {
                              const img = document.querySelector('#bgPlate img');
                              return !img || (img.complete && img.naturalWidth > 0);
                            }""",
                            timeout=5000,
                        )
                    except Exception as exc:  # a bad plate must not abort the clip
                        log.warning(
                            "Backdrop decode wait failed at frame %s (%s) — capturing anyway",
                            index,
                            exc,
                        )
                save(index, page.screenshot(type="jpeg", quality=quality))
                if index % _GC_FRAME_INTERVAL == 0:
                    gc.collect()
        if written != frames:
            raise RuntimeError(
                f"Low-memory capture wrote {written} frames, expected {frames}"
            )
        log.info("Phase A complete: %s JPEG frames on disk in %s", written, frame_dir)
        return written
    finally:
        # Explicit teardown order matters: closing the context alone leaves the
        # renderer process alive on Render's 512MB plan.
        for closer, label in (
            (page, "page"),
            (context, "context"),
            (browser, "browser"),
        ):
            if closer is None:
                continue
            try:
                closer.close()
            except Exception as exc:  # pragma: no cover - shutdown guard
                log.warning("Could not close %s after capture (%s)", label, exc)
        if playwright is not None:
            try:
                playwright.stop()
            except Exception as exc:  # pragma: no cover - shutdown guard
                log.warning("Could not stop Playwright after capture (%s)", exc)
        gc.collect()
        log.info("Phase A browser resources released before FFmpeg")


def _frame_dir() -> Path:
    """Dedicated disk staging area; ``tempfile`` resolves to /tmp on Render."""
    path = Path(tempfile.gettempdir()) / f"{_FRAME_DIR_PREFIX}{uuid.uuid4().hex}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def _ffmpeg_encode_command(
    config: Config,
    fps: int,
    audio_input: str,
    bed_input: str | None,
    filter_parts: list[str],
    total: float,
    destination_name: str,
    frame_dir: Path | None,
    low_memory: bool,
) -> list[str]:
    """Build the encode command; low memory reads disk frames, not stdin."""
    command = [
        config.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y",
    ]
    if frame_dir is None:
        command += [
            "-f", "image2pipe", "-framerate", str(fps), "-vcodec", "mjpeg", "-i", "-",
        ]
    else:
        command += [
            "-f", "image2", "-framerate", str(fps), "-start_number", "0",
            "-vcodec", "mjpeg", "-i", str(frame_dir / "frame_%06d.jpg"),
        ]
    command += ["-i", audio_input]
    if bed_input:
        command += ["-i", bed_input]
    command += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "[v]", "-map", "[a]",
    ]
    if low_memory:
        # One thread avoids libx264's multi-core lookahead buffers, which were
        # the second half of the 512MB spike after Chromium.
        command += [
            "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast",
            "-crf", "24",
            "-x264-params", "rc-lookahead=8:sync-lookahead=0:bframes=0",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
            "-movflags", "+faststart", "-t", f"{total:.3f}",
            destination_name,
        ]
    else:
        command += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-maxrate", "4200k", "-bufsize", "8400k",
            "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.2",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-movflags", "+faststart", "-t", f"{total:.3f}",
            destination_name,
        ]
    return command


def _wait_for_ffmpeg(
    command: list[str], workdir: Path, error_log: Path
) -> subprocess.Popen[bytes]:
    """Start an FFmpeg process with no stdin pipe (disk-frame mode)."""
    with error_log.open("wb") as error_handle:
        process = subprocess.Popen(
            command,
            cwd=str(workdir),
            stdout=subprocess.DEVNULL,
            stderr=error_handle,
        )
        try:
            return_code = process.wait()
        except BaseException:  # pragma: no cover - shutdown guard
            process.kill()
            raise
    if return_code != 0:
        tail = error_log.read_text(encoding="utf-8", errors="ignore")[-1800:]
        raise RuntimeError(f"FFmpeg mux failed ({return_code}): {tail}")
    return process


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def render_web_story(
    scenes: list[dict[str, Any]],
    words: list[dict[str, Any]],
    audio_path: Path,
    destination: Path,
    config: Config = CFG,
    captions_path: Path | None = None,
    video_mode: str = "animated_2d",
) -> Path:
    """Render a 1080×1920 Chromium Short and return the MP4 path."""
    mode = config.resolve_video_mode(video_mode)
    if mode not in {"animated_2d", "motion_graphics"}:
        raise ValueError(f"render_web_story cannot render mode '{mode}'")
    if not scenes:
        raise RuntimeError("Cannot render a story with no scenes")
    scenes = [dict(scene) for scene in scenes]
    craft = mode == "animated_2d" and not getattr(config, "web_ai_backdrops", False)
    if mode == "animated_2d":
        apply_craft_fields(scenes)
    if not shutil.which(config.ffmpeg_bin):
        raise RuntimeError(
            f"FFmpeg not found at '{config.ffmpeg_bin}'. Install FFmpeg or set FFMPEG_BIN."
        )

    audio_path = Path(audio_path)
    destination = Path(destination)
    workdir = destination.parent
    workdir.mkdir(parents=True, exist_ok=True)

    out_w, out_h = config.video_width, config.video_height
    if (out_w, out_h) != (1080, 1920):
        log.warning(
            "Web templates are authored for 1080x1920; rendering at %sx%s", out_w, out_h
        )
    # Capture cheap, upscale once: 720x1280 @ 24fps JPEG frames are ~2.6x
    # fewer pixels than 1080x1920 @ 30fps. Flat vector art survives the lanczos
    # upscale cleanly, and the ASS captions are burned *after* the scale so
    # they stay crisp at the final 1080x1920 resolution.
    low_memory = bool(getattr(config, "low_memory_mode", False))
    fps = (
        _LOW_MEMORY_FPS
        if low_memory
        else max(20, min(24, int(getattr(config, "web_fps", 24) or 24)))
    )
    quality = (
        _LOW_MEMORY_JPEG_QUALITY
        if low_memory
        else max(60, min(95, int(getattr(config, "web_jpeg_quality", 92) or 92)))
    )
    capture_w = 540 if low_memory and out_w >= 540 else (720 if out_w >= 720 else out_w)
    capture_h = max(1, int(round(capture_w * out_h / max(1, out_w))))
    stage_scale = capture_w / max(1, out_w)

    audio_duration = probe_duration(audio_path, config)
    if audio_duration <= 0:
        raise RuntimeError("Could not read the voiceover duration")
    fade_tail = max(0.0, float(getattr(config, "animated_fade_tail", 1.0) or 0.0))
    total = round(max(3.0, min(58.0, audio_duration + fade_tail)), 3)
    frames = max(1, int(round(total * fps)))

    durations = scene_durations(scenes, total)
    captions_path = captions_path or workdir / "captions.ass"
    build_ass(
        words,
        captions_path,
        total,
        config,
        scenes=scenes,
        durations=durations,
        margin_v=int(out_h * 0.17),
        font_size=max(48, int(out_w * 0.064)),
        alignment=2,
        max_words=2 if mode == "animated_2d" else 3,
        paper=craft,
    )

    wav_path = _to_wav(audio_path, workdir, config)
    amplitudes = _read_amplitudes(wav_path, fps)
    if not amplitudes:
        amplitudes = [0.0] * frames
    if len(amplitudes) < frames:
        amplitudes.extend([0.0] * (frames - len(amplitudes)))
    else:
        amplitudes = amplitudes[:frames]

    transitions: list[float] = []
    running = 0.0
    for duration in durations[:-1]:
        running += duration
        transitions.append(running)

    bed_path = None if craft else _ambient_bed(
        workdir, total, config, transitions=transitions, fade_tail=fade_tail
    )
    if craft:
        cues: list[tuple[float, str]] = []
        start = 0.0
        for scene, duration in zip(scenes, durations):
            cues.append((start + .04, "whoosh"))
            cues.append((start + .17, {"paper_whoosh": "pop"}.get(scene.get("sfx"), scene.get("sfx") or "pop")))
            start += duration
        bed_path = _write_ui_sfx(workdir / "craft_sfx.wav", total, cues)
    elif mode == "motion_graphics" and bed_path is not None:
        sfx_path = _write_ui_sfx(
            workdir / "motion_sfx.wav", total, _ui_cues(scenes, durations, total)
        )
        if sfx_path is not None:
            bed_path = _mix_bed_with_sfx(workdir, bed_path, sfx_path, config)
    elif mode == "animated_2d":
        cues = _animated_scene_sfx_cues(scenes, durations, total)
        sfx_path = build_sfx_track(workdir, cues, config, total)
        if sfx_path is not None:
            if bed_path is None:
                bed_path = sfx_path
            else:
                # SFX sit under the score and the voice: a roar accents the cut
                # instead of burying the narrator.
                mixed = _mix_bed_with_sfx(
                    workdir, bed_path, sfx_path, config,
                    sfx_volume=0.55, name="katha_bed_with_sfx.wav",
                )
                bed_path = mixed or bed_path

    music_volume = max(
        0.0,
        min(
            1.0,
            float(
                getattr(
                    config,
                    "motion_music_volume" if mode == "motion_graphics" else "web_music_volume",
                    0.14,
                )
                or 0.14
            ),
        ),
    )

    assets = _load_backdrops() if mode == "animated_2d" and not craft else {}
    ai_backdrops = (
        _storybook_backgrounds(scenes, workdir, config)
        if mode == "animated_2d" and not craft
        else {}
    )
    payload = _build_payload(
        scenes, words, amplitudes, fps, total, mode, assets, ai_backdrops
    )
    payload.update({"capture_width": capture_w, "burn_captions": True,
                    "visual_style": "paper_craft" if craft else "ai_illustrated"})
    html = _template_html(mode)

    subtitle = _escape_filter_path(captions_path, workdir)
    audio_input = (
        audio_path.name
        if audio_path.resolve().parent == workdir.resolve()
        else str(audio_path.resolve())
    )
    bed_input = None
    if bed_path is not None:
        bed_input = (
            bed_path.name
            if bed_path.resolve().parent == workdir.resolve()
            else str(bed_path.resolve())
        )

    filter_parts: list[str] = []
    # Upscale the fast capture to the authored 1080x1920 canvas first, then
    # burn the crisp captions on top of the full-resolution frame.
    upscale = f"scale={out_w}:{out_h}:flags=lanczos"
    if mode == "animated_2d":
        filter_parts.append(
            f"[0:v]{upscale},subtitles=filename='{subtitle}'[v]"
        )
    else:
        filter_parts.append(f"[0:v]{upscale}[v]")
    if bed_input:
        filter_parts.append(f"[2:a]volume={music_volume:.3f}[bed]")
        filter_parts.append(
            "[1:a][bed]amix=inputs=2:duration=longest:"
            "dropout_transition=0:normalize=0[a0]"
        )
    else:
        filter_parts.append("[1:a]anull[a0]")
    if fade_tail > 0:
        fade_start = max(0.0, total - fade_tail)
        filter_parts.append(
            f"[a0]afade=t=out:st={fade_start:.3f}:d={fade_tail:.3f}[a]"
        )
    else:
        filter_parts.append("[a0]anull[a]")

    frame_dir: Path | None = None
    command = _ffmpeg_encode_command(
        config, fps, audio_input, bed_input, filter_parts, total,
        destination.name, frame_dir, low_memory,
    )

    worker_cap = max(1, int(os.cpu_count() or 4))
    workers = max(
        1,
        min(int(getattr(config, "web_render_workers", 6) or 6), worker_cap, frames),
    )

    log.info(
        "Rendering %s · %s scenes · %s frames @ %sfps · %.1fs · capture %sx%s → %sx%s · %s workers · %s",
        "Motion Graphics" if mode == "motion_graphics" else "Paper Craft" if craft else "Illustrated Katha",
        len(scenes), frames, fps, total, capture_w, capture_h, out_w, out_h,
        workers, destination.name,
    )

    error_log = workdir / "web_render_ffmpeg.log"
    process: subprocess.Popen[bytes] | None = None
    try:
        if low_memory:
            # Phase A and Phase B are strictly sequential: Chromium is fully
            # stopped (and GC has run) before any FFmpeg process is created.
            frame_dir = _frame_dir()
            command = _ffmpeg_encode_command(
                config, fps, audio_input, bed_input, filter_parts, total,
                destination.name, frame_dir, True,
            )
            log.info(
                "Phase A: capturing %s frames to disk at %sx%s JPEG (quality %s)",
                frames, capture_w, capture_h, quality,
            )
            written = _capture_frames_to_disk(
                html, payload, frames, fps, quality, stage_scale,
                (capture_w, capture_h), _browser_args(config), frame_dir,
            )
            if written != frames:
                raise RuntimeError(
                    f"Low-memory capture wrote {written} frames, expected {frames}"
                )
            gc.collect()
            log.info("Phase B: encoding from disk with one FFmpeg thread")
            process = _wait_for_ffmpeg(command, workdir, error_log)
        else:
            with error_log.open("wb") as error_handle:
                process = subprocess.Popen(
                    command,
                    cwd=str(workdir),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=error_handle,
                )

                captured = _capture_frames(
                    html,
                    payload,
                    frames,
                    fps,
                    quality,
                    stage_scale,
                    (capture_w, capture_h),
                    workers,
                    _browser_args(config),
                    on_frame=None,
                )
                assert process.stdin is not None
                for shot in captured:
                    process.stdin.write(shot)
                process.stdin.close()
                return_code = process.wait()
                if return_code != 0:
                    tail = error_log.read_text(encoding="utf-8", errors="ignore")[-1800:]
                    raise RuntimeError(f"FFmpeg mux failed ({return_code}): {tail}")
    finally:
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except Exception:  # pragma: no cover - shutdown guard
                pass
        if frame_dir is not None:
            shutil.rmtree(frame_dir, ignore_errors=True)
            log.info("Removed temporary frame folder %s", frame_dir)

    if not destination.exists() or destination.stat().st_size < 10_000:
        tail = error_log.read_text(encoding="utf-8", errors="ignore")[-1800:]
        raise RuntimeError(f"Web render produced no usable MP4: {tail}")
    log.info(
        "Web render complete: %s (%.1f MB)",
        destination,
        destination.stat().st_size / (1024 * 1024),
    )
    return destination


__all__ = ["render_web_story"]

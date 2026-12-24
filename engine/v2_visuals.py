"""V2 scene visuals: Cloudflare FLUX.2 Klein, sequential and 512 MB-safe.

Only authenticated Cloudflare Workers AI endpoints are used. There is no
Hugging Face route and no anonymous queue in this module. One scene plate is
generated at a time; the first plate supplies a compact 384x384 subject
reference for continuity shots so each reference fits in one input tile.
"""

from __future__ import annotations

import base64
import binascii
import gc
import io
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from config import CFG, Config
from quota import estimate_flux_neurons, visual_profile
from stage_cache import StageCache, plate_hash, raw_bytes_hash

log = logging.getLogger("klipr.v2_visuals")


def _checkpoint(stage: str, **fields: Any) -> None:
    try:
        from v2_renderer import checkpoint

        checkpoint(stage, **fields)
    except Exception:
        pass

KLEIN_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
SCHNELL_MODEL = "@cf/black-forest-labs/flux-1-schnell"
_FLUX_BASE = "https://api.cloudflare.com/client/v4/accounts"
_CF_TIMEOUT = 90

# Shared art direction. The lower third stays deliberately quiet so burned-in
# Devanagari captions never fight the picture.
_NEGATIVE = (
    "no text, no letters, no words, no typography, no UI, no interface, "
    "no charts, no graphs, no logos, no watermark, no subtitles, no captions, "
    "no cropped heads, no headless figures, no deformed hands, no foreign currency, "
    "no US dollar bills, no baseball caps, no modern LED gadgets"
)
_LOWER_THIRD = "quiet uncluttered lower third reserved for captions"
_EXPOSURE = (
    "well-exposed warm golden dusk or clear natural daylight lighting, bright readable faces and textures, "
    "rich amber/teal contrast, NO pitch-black crushed shadows, NO muddy darkness"
)
_ANATOMY = (
    "Complete visible human heads, faces, and natural proportions; medium/wide shots showing "
    "full head-to-shoulders clearance; NO cropped heads, NO headless figures, NO deformed hands"
)
_REGIONAL = (
    "Match the exact historical era, setting, and wardrobe described in THIS story's fact_packet; "
    "never invent props, vehicles, or hardware from other stories. NO foreign currency, NO US dollar bills, "
    "NO baseball caps, NO modern LED gadgets unless THIS story demands them"
)
_DIVERSITY = (
    "distinct varied human faces, ages, and shirt colors (no clone crowds); "
    "Indian men in kurta-dhoti or trousers-shirt, never saree-like drapes on men"
)
_HOOK_FRAME0 = (
    "Frame 0 hook: open directly on the story's core puzzle, impossible object, "
    "or decisive action up close in the very first frame — the central anomaly "
    "subject fills the frame, matching the exact era, setting, and hardware "
    "described in THIS story's fact_packet. NEVER use a generic establishing "
    "shot, wide aerial landscape, empty skyline, empty room, or decorative "
    "scenery; never invent props or vehicles from other stories."
)
_HARDWARE = (
    "Every object, vehicle, and piece of hardware must be literal and faithful to "
    "the exact historical era, setting, and hardware described in THIS story's "
    "fact_packet — never substitute props, vehicles, or devices from other stories."
)

_STYLE_MYSTERY = (
    "cinematic Indian mystery, readable natural light, detailed open shadows, restrained "
    "teal and amber palette, grounded realistic Indian locations, 35mm film grain"
)
_STYLE_FOLKLORE = (
    "hand-painted Indian folklore, traditional miniature-inspired brushwork, warm "
    "earth pigments and faded gold, gentle painterly texture, storybook atmosphere"
)
_STYLE_DOCUMENTARY = (
    "documentary historical illustration, restrained editorial watercolour, muted "
    "sepia and slate tones, factual period detail, archival newsprint texture"
)

# Style selection is keyed on the story kind carried by the shots (or the idea
# packed into them). Longer, more specific terms are checked first.
_STYLE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("folklore", "folk tale", "fairytale", "fairy tale", "myth", "legend",
         "katha", "puppet", "storybook", "animated_2d", "devotional"),
        "hand-painted Indian folklore",
    ),
    (
        ("documentary", "historical", "history", "real event", "isro", "space",
         "science", "archaeology", "astronomy", "biography", "strange history"),
        "documentary historical illustration",
    ),
    (
        ("mystery", "cold case", "psychological", "crime", "unexplained",
         "thriller", "cinematic", "tech"),
        "dark cinematic Indian mystery",
    ),
)
_STYLE_TEXT = {
    "hand-painted Indian folklore": _STYLE_FOLKLORE,
    "documentary historical illustration": _STYLE_DOCUMENTARY,
    "dark cinematic Indian mystery": _STYLE_MYSTERY,
}

_PROMPT_FIELDS = (
    "visual_prompt", "image_prompt", "scene_prompt", "prompt", "keywords",
    "visual", "caption", "text", "title",
)


def _cf_value(name: str, config: Config) -> str:
    """Read a Cloudflare credential from config, then env (supports CF/CLOUDFLARE aliases)."""
    value = str(getattr(config, name, "") or "").strip()
    if value:
        return value
    aliases = {
        "cf_account_id": ("CF_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID"),
        "cf_api_token": ("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN"),
    }
    for env_name in aliases.get(name, (name.upper(),)):
        env_value = str(os.getenv(env_name, "") or "").strip()
        if env_value:
            return env_value
    return ""


def _flux_url(model: str, config: Config = CFG) -> str:
    """Authenticated Cloudflare Workers AI URL for one FLUX model."""
    account = _cf_value("cf_account_id", config)
    return f"{_FLUX_BASE}/{account}/ai/run/{model}"


def _normalize_reference(
    reference_bytes: bytes | None, max_side: int = 384
) -> bytes | None:
    """Downscale an image to <=384x384 so each reference fits in 1 input tile."""
    if not reference_bytes:
        return None
    side = max(128, min(384, int(max_side)))
    try:
        with Image.open(io.BytesIO(reference_bytes)) as image:
            image.load()
            image.thumbnail((side, side), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception as exc:  # a bad reference must not abort the whole story
        log.warning("Could not normalize FLUX reference image (%s)", exc)
        return bytes(reference_bytes)[: side * side * 4]


def build_flux_multipart(
    prompt: str,
    width: int = 864,
    height: int = 1536,
    seed: int | None = None,
    reference_bytes: bytes | None = None,
) -> tuple[dict, dict]:
    """Build ``(files, headers)`` for a Cloudflare FLUX multipart POST.

    Text fields use ``(None, value)`` tuples so ``requests`` sends them as plain
    form fields, and the optional reference is a 384x384-capped PNG part named
    ``input_image_0`` (one Cloudflare input tile). ``steps`` is deliberately
    never sent: FLUX.2 Klein picks its own schedule and rejects the old Schnell
    parameter.
    """
    token = _cf_value("cf_api_token", CFG)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, image/png",
    }
    files: dict[str, Any] = {
        "prompt": (None, str(prompt)),
        "width": (None, str(int(width))),
        "height": (None, str(int(height))),
    }
    if seed is not None:
        files["seed"] = (None, str(int(seed)))
    reference = _normalize_reference(reference_bytes)
    if reference is not None:
        files["input_image_0"] = ("reference.png", reference, "image/png")
    return files, headers


def _decode_base64_image(value: Any) -> bytes | None:
    """Decode one base64 payload, tolerating data URIs and nested dicts."""
    if isinstance(value, dict):
        for key in ("data", "image", "bytes", "bytesBase64Encoded"):
            if key in value:
                decoded = _decode_base64_image(value[key])
                if decoded:
                    return decoded
        return None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    raw = "".join(raw.split())
    if len(raw) < 64:
        return None
    try:
        decoded = base64.b64decode(raw, validate=False)
    except (ValueError, TypeError, binascii.Error):
        return None
    return decoded or None


def _find_image(node: Any, depth: int = 0) -> bytes | None:
    """Recursively find an image in a Cloudflare JSON response."""
    if depth > 8:
        return None
    if isinstance(node, dict):
        # Cloudflare's documented shape is result.image; try it first.
        for key in ("image", "data", "output", "bytesBase64Encoded", "result"):
            if key in node:
                decoded = _decode_base64_image(node[key])
                if decoded:
                    return decoded
        for value in node.values():
            decoded = _find_image(value, depth + 1)
            if decoded:
                return decoded
    elif isinstance(node, list):
        for value in node:
            decoded = _find_image(value, depth + 1)
            if decoded:
                return decoded
    elif isinstance(node, str):
        return _decode_base64_image(node)
    return None


def extract_image_bytes(response: Any) -> bytes:
    """Return image bytes from a binary response or a JSON ``result.image``.

    Raises ``ValueError`` when the response carries no usable image, so callers
    can fall back to the Schnell model instead of saving an error body.
    """
    content = getattr(response, "content", b"") or b""
    headers = getattr(response, "headers", {}) or {}
    content_type = str(headers.get("content-type", "") if hasattr(headers, "get") else "")
    magic = bytes(content[:12])
    is_binary = (
        content_type.lower().startswith("image/")
        or magic.startswith(b"\x89PNG")
        or magic.startswith(b"\xff\xd8\xff")
        or magic.startswith(b"RIFF")
        or magic.startswith(b"UklGR")  # base64-encoded WebP, handled below
    )
    if is_binary and len(content) > 1_000:
        return bytes(content)

    body: Any = None
    if hasattr(response, "json"):
        try:
            body = response.json()
        except (ValueError, TypeError):
            body = None
    if body is None and content:
        try:
            body = json.loads(bytes(content).decode("utf-8", errors="replace"))
        except (ValueError, UnicodeDecodeError):
            body = None

    image = _find_image(body)
    if image is None and isinstance(content, str):
        image = _decode_base64_image(content)
    if image is None or len(image) < 1_000:
        raise ValueError("Cloudflare FLUX response contained no image data")
    return image


def _style_bible(shots: list[dict], workdir: Path) -> tuple[str, str]:
    """Pick and persist one art-direction bible for the whole story."""
    bible_path = workdir / "style_bible.txt"
    if bible_path.exists():
        raw = bible_path.read_text(encoding="utf-8", errors="replace").split("\n", 1)
        name = raw[0].strip() if raw else ""
        text = raw[1].strip() if len(raw) > 1 else ""
        if name in _STYLE_TEXT and text:
            return name, text

    haystacks: list[str] = []
    for shot in shots or []:
        if not isinstance(shot, dict):
            continue
        parts = (
            shot.get("kind"), shot.get("story_kind"), shot.get("style"),
            shot.get("genre"), shot.get("niche"), shot.get("topic"),
            shot.get("title"),
        )
        haystacks.append(" ".join(str(part or "") for part in parts).lower())
    haystack = " ".join(haystacks)

    name = "dark cinematic Indian mystery"
    for terms, candidate in _STYLE_RULES:
        if any(term in haystack for term in terms):
            name = candidate
            break
    text = (
        f"{_STYLE_TEXT[name]}. {_EXPOSURE}. {_HARDWARE}. {_ANATOMY}. {_REGIONAL}. {_DIVERSITY}. "
        f"Consistent characters, wardrobe and locations across all shots. {_LOWER_THIRD}. {_NEGATIVE}."
    )
    bible_path.write_text(f"{name}\n{text}\n", encoding="utf-8")
    return name, text


def _shot_prompt(shot: dict, index: int, style_text: str, *, use_reference: bool = False) -> str:
    """Compose an English image prompt without leaking narration style cues."""
    base = ""
    for field in _PROMPT_FIELDS:
        value = str(shot.get(field) or "").strip()
        if value:
            base = value
            break
    # Script text is Devanagari; the image model needs the English visual brief.
    base = re.sub(r"[\u0900-\u097f]", " ", base)
    base = re.sub(r"[\"'`\\]", "", base)
    base = " ".join(base.split())[:420]
    if not base:
        base = f"Indian story scene {index + 1}, cinematic composition"
    hook = f" {_HOOK_FRAME0}" if index == 0 else ""
    continuity = ""
    if use_reference and index > 0:
        continuity = " distinct camera angle, completely new framing and distance from previous shot,"
    return f"{base}.{hook}{continuity} {style_text}. {_LOWER_THIRD}. {_NEGATIVE}."


def _shot_seed(shot: dict, index: int) -> int:
    try:
        value = int(shot.get("seed") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else 6200 + index * 137


def _should_use_reference(shot: dict, index: int) -> bool:
    """Use Shot 1 reference only for explicit protagonist-face continuity.

    Wide/object/environment shots must NOT reuse Shot 1 as reference to avoid
    scene cloning/duplicate framing.
    """
    if index <= 0:
        return False
    text = " ".join(str(shot.get(k) or "") for k in ("visual_prompt", "image_prompt", "scene_prompt", "prompt", "visual", "caption", "text")).lower()
    if not text:
        return False
    wants_face = any(k in text for k in ("same protagonist", "same character", "same face", "same person")) and any(k in text for k in ("face", "portrait"))
    is_wide_object = any(k in text for k in ("wide shot", "wide angle", "establishing", "landscape", "object", "satellite", "vehicle", "room", "empty", "environment", "hands exchanging", "currency", "money"))
    return wants_face and not is_wide_object


def is_hero_shot(shot: dict, index: int, total: int) -> bool:
    """Hook, reveal and character-continuity shots keep the hero resolution."""
    if index == 0 or index == total - 1:
        return True
    if _should_use_reference(shot, index):
        return True
    text = " ".join(
        str(shot.get(k) or "")
        for k in ("visual_prompt", "image_prompt", "scene_prompt", "prompt", "keywords", "visual", "caption")
    ).lower()
    return any(k in text for k in (
        "reveal", "climax", "same protagonist", "same character", "same face",
        "portrait", "hero shot", "close-up face",
    ))


def shot_size(
    shot: dict, index: int, total: int, profile: dict[str, Any]
) -> tuple[int, int]:
    """Pick hero or compact insert dimensions for one shot."""
    return tuple(profile["hero"] if is_hero_shot(shot, index, total) else profile["insert"])


def _generate_one(
    prompt: str,
    width: int,
    height: int,
    seed: int,
    reference_bytes: bytes | None,
    config: Config,
    *,
    cache: StageCache | None = None,
    ref_hash: str = "",
) -> tuple[bytes, str, bool, int]:
    """Generate one plate on Klein, falling back to Schnell on any error.

    Returns ``(payload, model, cache_hit, flux_requests)``. A valid cached
    plate keyed by model|WxH|seed|ref_hash|prompt skips the network entirely.
    """
    cache = cache or StageCache(None)
    for model in (KLEIN_MODEL, SCHNELL_MODEL):
        cached = cache.get_plate(plate_hash(model, width, height, seed, ref_hash, prompt))
        if cached is not None:
            return cached.read_bytes(), model, True, 0

    account = _cf_value("cf_account_id", config)
    token = _cf_value("cf_api_token", config)
    if not account or not token:
        raise RuntimeError(
            "Cloudflare FLUX needs CF_ACCOUNT_ID/CLOUDFLARE_ACCOUNT_ID and "
            "CF_API_TOKEN/CLOUDFLARE_API_TOKEN (env or engine/.env)"
        )
    timeout = max(30, int(getattr(config, "web_ai_timeout", 90) or 90))
    errors: list[str] = []
    requests_made = 0
    for model in (KLEIN_MODEL, SCHNELL_MODEL):
        files, _headers = build_flux_multipart(
            prompt, width=width, height=height, seed=seed, reference_bytes=reference_bytes
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, image/png",
        }
        try:
            requests_made += 1
            response = requests.post(
                _flux_url(model, config), headers=headers, timeout=timeout,
                **({"files": files} if model == KLEIN_MODEL else {"json": {
                    "prompt": prompt, "width": width, "height": height, "seed": seed}})
            )
        except requests.RequestException as exc:
            errors.append(f"{model}: {type(exc).__name__}")
            continue
        if response.status_code >= 400:
            errors.append(f"{model}: HTTP {response.status_code}")
            continue
        try:
            return extract_image_bytes(response), model, False, requests_made
        except ValueError as exc:
            errors.append(f"{model}: {exc}")
    raise RuntimeError("Cloudflare FLUX failed for scene: " + "; ".join(errors)[:400])


def _save_scene(payload: bytes, workdir: Path, index: int) -> Path:
    """Validate and persist one generated plate with the right suffix."""
    prefix = bytes(payload[:12])
    suffix = (
        ".png" if prefix.startswith(b"\x89PNG")
        else ".webp" if payload[:4] == b"RIFF" and payload[8:12] == b"WEBP"
        else ".jpg"
    )
    target = workdir / f"scene_{index + 1:02d}{suffix}"
    try:
        with Image.open(io.BytesIO(payload)) as probe:
            probe.verify()
    except Exception as exc:
        raise RuntimeError(f"FLUX returned an unreadable image for scene {index + 1}: {exc}")
    target.write_bytes(payload)
    return target


def _save_reference(image_path: Path, destination: Path, side: int = 384) -> None:
    """Crop a compact square around the main subject and save it as PNG."""
    side = max(128, min(384, int(side)))
    with Image.open(image_path) as image:
        image.load()
        width, height = image.size
        crop_side = min(width, height)
        left = max(0, (width - crop_side) // 2)
        # The subject normally sits in the upper half of a 9:16 plate.
        top = max(0, min(height - crop_side, int(height * 0.20)))
        crop = image.crop((left, top, left + crop_side, top + crop_side))
        crop = crop.convert("RGB").resize((side, side), Image.Resampling.LANCZOS)
        crop.save(destination, format="PNG")
        crop.close()


def generate_scene_images(
    shots: list[dict],
    workdir: Path,
    config: Config = CFG,
    *,
    cache_dir: Path | None = None,
    profile: str | None = None,
    stats: dict[str, Any] | None = None,
) -> tuple[list[Path], str]:
    """Generate one FLUX plate per shot, sequentially, with a compact subject ref.

    Shot 1 is generated first and its 384x384 subject crop is passed as
    ``input_image_0`` for explicit character-continuity shots. Resolution follows
    the adaptive visual profile (balanced: 720x1280 hero / 512x896 inserts).
    Valid same-idea plates are reused from the content-addressed stage cache.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    shots = [shot if isinstance(shot, dict) else {} for shot in (shots or [])]
    prof = visual_profile(config, profile)
    cache = StageCache(cache_dir) if (
        cache_dir is not None and getattr(config, "v2_stage_cache_enabled", True)
    ) else StageCache(None)
    if stats is not None:
        stats.update({
            "profile": prof["name"],
            "hero_size": f"{prof['hero'][0]}x{prof['hero'][1]}",
            "insert_size": f"{prof['insert'][0]}x{prof['insert'][1]}",
            "ref_max": prof["ref_max"],
            "plates": 0,
            "plate_cache_hits": 0,
            "flux_requests": 0,
            "estimated_neurons": 0.0,
            "estimated_full_neurons": 0.0,
        })
    if not shots:
        return [], "v2_visuals: no shots, no images generated"

    style_name, style_text = _style_bible(shots, workdir)
    reference_path = workdir / "reference_subject.png"
    images: list[Path] = []
    engines: list[str] = []

    for index, shot in enumerate(shots):
        _checkpoint(f"plate_{index + 1}_generate_start", scene=index + 1)
        use_reference = _should_use_reference(shot, index)
        prompt = _shot_prompt(shot, index, style_text, use_reference=use_reference)
        width, height = shot_size(shot, index, len(shots), prof)
        reference_bytes = _normalize_reference(
            reference_path.read_bytes() if use_reference and reference_path.exists() else None,
            prof["ref_max"],
        )
        ref_hash = raw_bytes_hash(reference_bytes)
        seed = _shot_seed(shot, index)
        payload, model, cache_hit, requests_made = _generate_one(
            prompt, width, height, seed, reference_bytes, config,
            cache=cache, ref_hash=ref_hash,
        )
        image_path = _save_scene(payload, workdir, index)
        if not cache_hit:
            cache.put_plate(plate_hash(model, width, height, seed, ref_hash, prompt), image_path)
        neurons = estimate_flux_neurons(width, height, ref_count=1 if reference_bytes else 0)
        del payload
        del reference_bytes
        gc.collect()
        images.append(image_path)
        engines.append("flux-2-klein-4b" if "klein" in model else "flux-1-schnell")
        if index == 0:
            _save_reference(image_path, reference_path, side=prof["ref_max"])
        if stats is not None:
            stats["plates"] += 1
            stats["plate_cache_hits"] += int(cache_hit)
            stats["flux_requests"] += requests_made
            stats["estimated_neurons"] = round(float(stats["estimated_neurons"]) + (0.0 if cache_hit else neurons), 2)
            stats["estimated_full_neurons"] = round(float(stats["estimated_full_neurons"]) + neurons, 2)
        _checkpoint(f"plate_{index + 1}_generate_done", scene=index + 1, model=model, size=f"{width}x{height}", cache_hit=cache_hit)
        log.info(
            "V2 scene %s (%sx%s) %s with %s (reference=%s, cache_hit=%s)",
            index + 1, width, height,
            "reused" if cache_hit else "generated", model, use_reference, cache_hit,
        )

    summary = (
        f"v2_visuals: {len(images)} sequential Cloudflare FLUX plates, "
        f"profile={prof['name']}, hero={prof['hero'][0]}x{prof['hero'][1]}, "
        f"insert={prof['insert'][0]}x{prof['insert'][1]}, "
        f"style={style_name}, models={','.join(sorted(set(engines)))}, "
        f"klein={engines.count('flux-2-klein-4b')}, "
        f"schnell_fallback={engines.count('flux-1-schnell')}, "
        f"cache_hits={stats.get('plate_cache_hits', 0) if stats is not None else 0}, "
        f"reference=compact_{prof['ref_max']}px_selective_face_continuity_only"
    )
    return images, summary


__all__ = [
    "KLEIN_MODEL", "SCHNELL_MODEL", "build_flux_multipart",
    "extract_image_bytes", "is_hero_shot", "shot_size", "generate_scene_images",
]

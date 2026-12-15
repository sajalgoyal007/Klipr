"""Shared display-language boundary. Never romanize Hindi or guess a translation."""

from __future__ import annotations

import os
import re
import unicodedata

DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")
_DEVANAGARI = re.compile(r"[\u0900-\u097f]")


def clean_hindi(value: object) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    text = re.sub(r"[\x00-\x1f\x7f\u200b\ufeff]", " ", text)
    return " ".join(text.split()).translate(DIGITS)


def is_hindi(value: object) -> bool:
    text = clean_hindi(value)
    return bool(_DEVANAGARI.search(text)) and all(
        not char.isalpha() or "\u0900" <= char <= "\u097f" for char in text
    )


def spoken_hindi(value: object) -> str:
    text = clean_hindi(value)
    if not is_hindi(text):
        raise ValueError("Narration must be Devanagari Hindi; regenerate the scene")
    return text


def hindi_caption(caption: object, spoken: object = "") -> str:
    # Narration is the source of truth, even when a model supplies a paraphrase.
    if is_hindi(spoken):
        return clean_hindi(spoken)
    if is_hindi(caption):
        return clean_hindi(caption)
    return ""


_LABELS = {
    "asli sach": "असली सच", "shocking twist": "चौंकाने वाला मोड़",
    "without": "बिना", "with": "साथ", "before": "पहले", "after": "बाद में",
    "growth": "बढ़त", "views": "दर्शक", "reach": "पहुँच", "retention": "जुड़ाव",
    "momentum": "रफ़्तार", "old way": "पुराना तरीका", "new way": "नया तरीका",
}


def hindi_label(value: object, fallback: str = "असली सच", limit: int = 48) -> str:
    raw = str(value or "").strip()
    text = _LABELS.get(raw.lower(), raw)
    text = re.sub(r"\bage\s*(\d+)\b", r"उम्र \1 वर्ष", text, flags=re.I)
    text = re.sub(r"(\d+)\s*tons?\b", r"\1 टन", text, flags=re.I)
    text = clean_hindi(text)
    if not is_hindi(text):
        text = clean_hindi(fallback)
    # Truncate at a word boundary, never split a Devanagari grapheme.
    result = ""
    for word in text.split():
        if len((result + " " + word).strip()) > limit:
            break
        result = (result + " " + word).strip()
    return result or clean_hindi(fallback)


def devanagari_font(configured: str = "") -> str:
    if configured.lower() in {"nirmala ui", "noto sans devanagari", "mangal"}:
        return configured
    return "Nirmala UI" if os.name == "nt" else "Noto Sans Devanagari"

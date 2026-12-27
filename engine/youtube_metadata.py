"""Clean, searchable YouTube Shorts metadata for Klipr V2.

Keeps titles crisp and hashtag-free, builds a unique structured Hindi/bilingual
description with source attribution, limits hashtags to 3-5 across the whole
upload, and produces 5-8 hashtag-free keyword tags for ``snippet.tags``.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

IDEAL_TITLE_CHARS = 70
MAX_TITLE_CHARS = 100
MIN_HASHTAGS = 3
MAX_HASHTAGS = 5
MIN_BACKEND_TAGS = 5
MAX_BACKEND_TAGS = 8
MAX_BACKEND_TAG_CHARS = 29
MAX_BACKEND_TAG_TOTAL = 499

BANNED_GENERIC_TAGS = frozenset({
    "viral", "viralvideo", "viralvideos", "viralshort", "viralshorts",
    "trending", "fyp", "foryou", "explore", "reels", "short", "shorts_video",
    "youtube", "yt", "ytshorts", "subscribe", "likes", "share", "viralhindi",
})
INTERNAL_TAGS = frozenset({"v2", "cinematic_story", "review_required", "klipr"})
INTERNAL_TAG_PREFIXES = ("v2:", "klipr:", "v2_metadata=", "review_required:")

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF\u2600-\u27BF\uFE0F\u200D]"
)
_HASHTAG_RE = re.compile(r"#([A-Za-z0-9_\u0900-\u097F]+)")
_URL_RE = re.compile(r"https?://\S+", re.I)
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]+")
_NON_TAG_CHARS_RE = re.compile(r"[^a-zA-Z0-9 \-]")
_ALL_CAPS_WORD_RE = re.compile(r"\b[A-Z]{4,}\b")
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "into", "about", "that", "this",
    "were", "was", "are", "why", "how", "what", "when", "where",
    "shorts", "short", "video", "story", "facts", "hindi", "true",
})

# Broad niche buckets keyed by subject terms in the fact packet / idea title.
_NICHE_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"lothal|dockyard|indus|harappa|archaeol|asi\.nic|excavat", re.I),
     ("IndianHistory", "Archaeology")),
    (re.compile(r"\b(?:isro|chandrayaan|aditya|satellite|rocket|space|moon|mars|nasa)\b", re.I),
     ("ISRO", "ScienceFacts")),
    (re.compile(r"\b(?:flight|hijack|kandahar|airlines|aviation|aircraft)\b", re.I),
     ("IndianHistory", "HistoryFacts")),
    (re.compile(r"brahmagupta|mathemat|zero|astronom|scientist|physics|invent", re.I),
     ("ScienceFacts", "IndianHistory")),
    (re.compile(r"temple|mandir|king|empire|mughal|rajput|battle|palace", re.I),
     ("IndianHistory", "Heritage")),
)

# Romanized Hindi spellings for searchable keyword tags.
_HINDI_TO_ROMAN: dict[str, str] = {
    "अपहरण": "apaharan", "अफगानिस्तान": "afghanistan", "कंधार": "kandahar",
    "काठमांडू": "kathmandu", "दिल्ली": "delhi", "फ्लाइट": "flight",
    "विमान": "viman", "यात्री": "yatri", "हाइजैकर्स": "hijackers",
    "लोथल": "lothal", "बंदरगाह": "bandargah", "सिंधु": "sindhu",
    "घाटी": "ghati", "सभ्यता": "sabhyata", "गुजरात": "gujarat",
    "ईंटें": "eenten", "ईंट": "eent", "व्यापार": "vyapar", "तालाब": "talab",
    "बेसिन": "basin", "प्राचीन": "prachin", "डॉकयार्ड": "dockyard",
    "इसरो": "isro", "चंद्रयान": "chandrayaan", "उपग्रह": "upagraha",
    "अंतरिक्ष": "antariksh", "रॉकेट": "rocket", "वैज्ञानिक": "vaigyanik",
    "सूर्य": "surya", "चाँद": "chand", "खोज": "khoj", "रहस्य": "rahasya",
    "इतिहास": "itihas", "कहानी": "kahani", "सच्ची": "sachchi", "घटना": "ghatna",
    "तथ्य": "tathya", "मंदिर": "mandir", "सम्राट": "samrat", "युद्ध": "yuddh",
    "साम्राज्य": "samrajya", "बौद्ध": "bauddh", "शिल्प": "shilp",
    "इंजीनियरिंग": "engineering", "हारप्पा": "harappa", "मोहेंजोदारो": "mohenjodaro",
    "दहशत": "dahshat", "बचाव": "bachav", "सीमा": "seema", "सफर": "safar",
    "जमीन": "zameen", "पुरानी": "purani", "अनोखा": "anokha", "अनोखी": "anokhi",
}

# Distinctly Romanized Hindi terms, used to classify raw SEO tags. English
# spellings shared with proper nouns (flight, kandahar, delhi, isro) stay in
# the English bucket so Romanized Hindi variants are not crowded out.
_ROMAN_ONLY_VALUES = frozenset({
    "apaharan", "yatri", "viman", "bandargah", "sindhu", "ghati", "sabhyata",
    "eenten", "eent", "vyapar", "talab", "prachin", "upagraha", "antariksh",
    "vaigyanik", "surya", "chand", "khoj", "rahasya", "itihas", "kahani",
    "sachchi", "ghatna", "tathya", "samrat", "yuddh", "samrajya", "bauddh",
    "shilp", "dahshat", "bachav", "seema", "safar", "zameen", "purani",
    "anokha", "anokhi", "hijackers",
})


def _clean_text(value: Any) -> str:
    text = str(value or "")
    text = _EMOJI_RE.sub("", text)
    return " ".join(text.split())


def _strip_url_spam(text: str) -> str:
    return " ".join(_URL_RE.sub("", text).split())


def _is_banned_tag(token: str) -> bool:
    raw_low = str(token or "").strip().lower().lstrip("#")
    compact = re.sub(r"[^a-z0-9]", "", raw_low)
    return (
        not compact
        or raw_low in BANNED_GENERIC_TAGS
        or compact in {re.sub(r"[^a-z0-9]", "", t) for t in BANNED_GENERIC_TAGS}
        or raw_low in INTERNAL_TAGS
        or compact in INTERNAL_TAGS
        or raw_low.startswith(INTERNAL_TAG_PREFIXES)
        or compact.startswith(("v2", "reviewrequired", "klipr"))
    )


def _normalize_hashtag(raw: Any) -> str:
    if _is_banned_tag(str(raw or "").lstrip("#")):
        return ""
    token = re.sub(r"[^A-Za-z0-9]", "", str(raw or "").lstrip("#"))
    if not token or _is_banned_tag(token.lower()):
        return ""
    low = token.lower()
    if low in {"shorts", "short"}:
        return "#Shorts"
    return "#" + token[0].upper() + token[1:]


def sanitize_youtube_title(raw: Any, *, fallback: str = "Klipr Short") -> str:
    """Remove all hashtags/spam from a title and enforce the <=100 char cap."""
    text = str(raw or "")
    # Strip hashtags (including the `#Short` singular typo and generic spam tags).
    text = _HASHTAG_RE.sub(" ", text)
    text = _clean_text(text).strip(" -|–—:.,!\"'")
    # Anti-shout: no ALL CAPS words in titles.
    text = _ALL_CAPS_WORD_RE.sub(lambda m: m.group(0).capitalize(), text)
    if len(text) > MAX_TITLE_CHARS:
        cut = text[:IDEAL_TITLE_CHARS].rsplit(" ", 1)[0]
        text = (cut or text[:IDEAL_TITLE_CHARS]).strip(" -|–—:.,!\"'")
        if len(text) > MAX_TITLE_CHARS:
            text = text[:MAX_TITLE_CHARS].rstrip()
    return text or fallback


def _english_entity(raw: Any) -> str:
    text = _clean_text(raw).replace("_", " ")
    text = _HASHTAG_RE.sub(" ", text)
    text = text.strip(" -|–—:.,!\"'")
    if not text:
        return ""
    words = [w for w in re.split(r"\s+", text) if re.search(r"[A-Za-z0-9]", w)]
    return " ".join(words[:8]).strip()


def _hindi_lead(raw: Any, *, max_words: int = 6) -> str:
    text = _HASHTAG_RE.sub(" ", str(raw or ""))
    text = _clean_text(text)
    # Split on sentence punctuation so the first punchy clause leads.
    first = re.split(r"[।.!?\n]", text, maxsplit=1)[0].strip(" -|–—:,")
    words = first.split()[:max_words]
    if any(_DEVANAGARI_RE.search(word) for word in words) and any(
        not _DEVANAGARI_RE.search(word) for word in words
    ):
        # Mixed-script title: keep the Devanagari subject; the English entity
        # is added separately in parentheses so it is not duplicated.
        words = [word for word in words if _DEVANAGARI_RE.search(word)]
    joined = " ".join(words).strip(" -|–—:,")
    while joined.startswith(("और ", "का ", "की ", "के ")):
        joined = joined.split(" ", 1)[1]
    while joined.endswith((" का", " की", " के", " और", " में")):
        joined = joined.rsplit(" ", 1)[0]
    if _DEVANAGARI_RE.search(joined):
        return joined
    return ""


def _source_domain(source_urls: Any, fact_packet: Any = None) -> str:
    urls = list(source_urls or [])
    if isinstance(fact_packet, dict):
        urls.extend(fact_packet.get("source_urls") or [])
        for fact in fact_packet.get("facts") or []:
            if isinstance(fact, dict) and fact.get("source_url"):
                urls.append(fact["source_url"])
    for url in urls:
        host = urlparse(str(url or "")).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        if host and "." in host:
            return host
    return "verified reference"


def _broad_niche_tags(topic_text: str, niche: str) -> list[str]:
    out: list[str] = []
    custom = _normalize_hashtag(niche) if niche else ""
    if custom and custom.lower() != "#shorts":
        out.append(custom)
    for pattern, tags in _NICHE_RULES:
        if pattern.search(topic_text):
            out.extend("#" + tag for tag in tags)
            break
    if not out:
        out.extend(("#IndianHistory", "#ScienceFacts"))
    return list(dict.fromkeys(out))


def _topic_hashtags(english_entity: str, fact_text: str) -> list[str]:
    out: list[str] = []
    words = [
        w for w in re.split(r"[^A-Za-z0-9]+", english_entity)
        if w and w.lower() not in _STOPWORDS
    ]
    if words:
        # Keep the full entity (e.g. #IndianAirlines814 / #LothalAncientDockyard).
        for count in (4, 3, 2):
            joined = "".join(w.capitalize() for w in words[:count])
            if len(joined) <= 30:
                token = _normalize_hashtag(joined)
                if token:
                    out.append(token)
                    break
    # Concrete proper nouns from the verified fact packet (Kandahar, Lothal...).
    for match in re.findall(r"\b[A-Z][a-zA-Z0-9]{2,}\b", fact_text):
        token = _normalize_hashtag(match)
        if token and token.lower() not in {"#the", "#india", "#indian"}:
            out.append(token)
    for word in words[:2]:
        token = _normalize_hashtag(word)
        if token and len(token) > 4:
            out.append(token)
    return list(dict.fromkeys(out))


def _hashtag_base_word(token: str) -> str:
    """Extract the leading base word of a CamelCase hashtag for dedup."""
    words = re.findall(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z0-9]+", str(token or ""))
    base = (words[0] if words else str(token or "")).lower()
    if len(base) > 3 and base.endswith("s") and not base.endswith("ss"):
        base = base[:-1]
    return base


def build_hashtags(
    raw_tags: Any,
    *,
    english_entity: str = "",
    fact_text: str = "",
    niche: str = "",
    min_count: int = MIN_HASHTAGS,
    max_count: int = MAX_HASHTAGS,
) -> list[str]:
    """Return 3-5 clean single-token relevant hashtags with #Shorts first."""
    seed: list[str] = ["#Shorts"]
    seen_bases = {_hashtag_base_word("#Shorts")}
    # Broad niche first (1-2), then exact-topic hashtags, then any clean single
    # hashtag the writer supplied. Multi-word tags never become hashtags.
    for tag in _broad_niche_tags(f"{english_entity} {fact_text}", niche):
        base = _hashtag_base_word(tag.lstrip("#"))
        if tag not in seed and (not base or base not in seen_bases):
            seed.append(tag)
            if base:
                seen_bases.add(base)
    for tag in _topic_hashtags(english_entity, fact_text):
        base = _hashtag_base_word(tag.lstrip("#"))
        if tag not in seed and (not base or base not in seen_bases):
            seed.append(tag)
            if base:
                seen_bases.add(base)
    for raw in (raw_tags or []):
        if " " in str(raw) or "\t" in str(raw) or "\n" in str(raw):
            continue
        tag = _normalize_hashtag(raw)
        base = _hashtag_base_word(tag.lstrip("#")) if tag else ""
        if tag and tag not in seed and (not base or base not in seen_bases):
            seed.append(tag)
            if base:
                seen_bases.add(base)
    for tag in ("#HindiShorts", "#HistoryFacts", "#InterestingFacts"):
        base = _hashtag_base_word(tag.lstrip("#"))
        if tag not in seed and base not in seen_bases:
            seed.append(tag)
            seen_bases.add(base)
    out = seed[:max(1, min(max_count, len(seed)))]
    while len(out) < min_count:
        for fallback in ("#Shorts", "#HindiShorts", "#HistoryFacts", "#InterestingFacts"):
            if fallback not in out:
                out.append(fallback)
                break
        else:
            break
    return out[:max_count]


def public_hashtag_tokens(
    hashtags: Any,
    *,
    min_count: int = MIN_HASHTAGS,
    max_count: int = MAX_HASHTAGS,
) -> list[str]:
    """Return 3-5 clean single-token lowercase hashtag words (no '#', no spaces).

    Used for public-facing ``drafts.tags`` chips so neither the dashboard nor
    any downstream consumer displays ``#assam birds`` / ``#ghatna anokhi``.
    """
    tokens: list[str] = []
    seen_bases: set[str] = set()
    for raw in (hashtags or []):
        token = re.sub(r"[^A-Za-z0-9]", "", str(raw or "").lstrip("#"))
        if not token or _is_banned_tag(token.lower()):
            continue
        base = _hashtag_base_word(token)
        if base in seen_bases:
            continue
        seen_bases.add(base)
        tokens.append(token.lower())
        if len(tokens) >= max_count:
            break
    while len(tokens) < min_count:
        for fallback in ("shorts", "hindishorts", "historyfacts", "interestingfacts"):
            if fallback not in tokens:
                tokens.append(fallback)
                break
        else:
            break
    return tokens[:max_count]


def _source_reference(fact_packet: Any) -> str:
    if not isinstance(fact_packet, dict):
        return ""
    for key in ("source_label", "source_title", "reference"):
        value = _clean_text(fact_packet.get(key))
        if value and not value.startswith("http"):
            return value[:80]
    return ""


def _story_cta(subject: str) -> str:
    cleaned = subject.strip(" -|–—:,;")
    while cleaned.endswith((" का", " की", " के", " और", " में")):
        cleaned = cleaned.rsplit(" ", 1)[0]
    if _DEVANAGARI_RE.search(cleaned):
        return (
            f"क्या आपको लगता है कि {cleaned} में सबसे हैरान करने वाला हिस्सा क्या था? "
            "कॉमेंट में बताएं।"
        )
    return (
        f"क्या आपको लगता है कि {cleaned} के पीछे का यह twist सबसे हैरान करने वाला है? "
        "कॉमेंट में बताएं।"
    )


def build_youtube_description(
    raw_description: Any,
    *,
    title: str = "",
    english_entity: str = "",
    fact_packet: Any = None,
    source_urls: Any = None,
    niche: str = "",
    hashtags: list[str] | None = None,
) -> str:
    """Build a unique 3-part Hindi/bilingual description with 3-5 hashtags last."""
    packet = fact_packet if isinstance(fact_packet, dict) else {}
    raw = str(raw_description or "")
    # Harvest any user-provided hashtags before stripping them from the prose.
    provided_hashtags = [
        match for match in _HASHTAG_RE.findall(raw)
        if not _is_banned_tag(match)
    ]
    fact_text = " ".join(
        _clean_text(fact.get("statement") or fact.get("text") or "")
        for fact in (packet.get("facts") or [])
        if isinstance(fact, dict)
    )
    tags = hashtags or build_hashtags(
        provided_hashtags,
        english_entity=english_entity or str(packet.get("topic") or ""),
        fact_text=fact_text,
        niche=niche,
    )
    # Keep 3-5 clean hashtags, no banned generic tags, no duplicates.
    tags = list(dict.fromkeys(
        tag for tag in (_normalize_hashtag(t) for t in tags) if tag
    ))[:MAX_HASHTAGS]
    while len(tags) < MIN_HASHTAGS:
        tags = build_hashtags(
            tags, english_entity=english_entity, fact_text=fact_text, niche=niche,
        )

    # Strip all hashtags/URLs from prose lines; never echo raw title alone.
    clean_title = sanitize_youtube_title(title)
    prose_lines: list[str] = []
    for line in raw.splitlines():
        line = _HASHTAG_RE.sub(" ", line)
        line = _strip_url_spam(line)
        line = _clean_text(line).strip(" -|–—:,;")
        if line and line.lower() not in {clean_title.lower(), "shorts"}:
            prose_lines.append(line)
    if len(prose_lines) > 2:
        # Collapse extra prose into 1-2 context sentences.
        prose_lines = [" ".join(prose_lines[:2])]
    context = prose_lines[0] if prose_lines else ""
    if not context:
        first_fact = next(
            (_clean_text(fact.get("statement") or fact.get("text") or "")
             for fact in (packet.get("facts") or []) if isinstance(fact, dict)),
            "",
        )
        context = first_fact or (
            f"{clean_title} की सच्ची घटना और इसके पीछे का हिस्सा।"
            if _DEVANAGARI_RE.search(clean_title) else clean_title
        )

    hindi_lead = _hindi_lead(clean_title or raw, max_words=5)
    entity = _english_entity(english_entity or packet.get("topic") or "")
    if hindi_lead and entity:
        lead = f"{hindi_lead} ({entity}) — {context}" if context else f"{hindi_lead} ({entity})"
    elif hindi_lead:
        lead = f"{hindi_lead} — {context}" if context else hindi_lead
    elif entity:
        lead = f"{entity}: {context}" if context else entity
    else:
        lead = context or clean_title

    lead_words = (hindi_lead or clean_title).split()
    subject_words = [lead_words[0]] if lead_words else []
    for word in lead_words[1:3]:
        if word in {"और", "का", "की", "के", "में", "से", "पर"}:
            break
        subject_words.append(word)
    subject = " ".join(subject_words).strip(" -|–—:,") if subject_words else entity or clean_title
    cta = next((line for line in prose_lines[1:] if "?" in line or "？" in line), "")
    if not cta:
        cta = _story_cta(subject)

    domain = _source_domain(source_urls, packet)
    reference = _source_reference(packet)
    ref_label = f"{domain} ({reference})" if reference and reference.lower() not in domain.lower() else domain
    attribution = f"स्रोत: {ref_label} · दृश्य AI से पुनर्निर्मित।"

    parts = [lead, cta, attribution, " ".join(tags)]
    return "\n\n".join(part.strip() for part in parts if part.strip())[:5000]


def _romanized_hindi_variants(text: str) -> list[str]:
    out: list[str] = []
    for word in _DEVANAGARI_RE.findall(str(text or "")):
        roman = _HINDI_TO_ROMAN.get(word)
        if roman and roman not in out:
            out.append(roman)
    return out


def sanitize_backend_tags(
    raw_tags: Any,
    *,
    title: str = "",
    english_entity: str = "",
    fact_text: str = "",
    description: str = "",
    niche: str = "",
) -> list[str]:
    """Return 5-8 focused keyword phrases, English + Romanized Hindi, <30 chars each."""
    candidates: list[str] = []
    english: list[str] = []
    romanized: list[str] = []

    def add(tag: Any, bucket: list[str]) -> None:
        cleaned = _NON_TAG_CHARS_RE.sub("", str(tag or "")).strip().lower()
        cleaned = " ".join(cleaned.split())
        if (
            len(cleaned) < 3
            or len(cleaned) > MAX_BACKEND_TAG_CHARS
            or _is_banned_tag(cleaned)
            or "#" in cleaned
            or cleaned in candidates
        ):
            return
        candidates.append(cleaned)
        bucket.append(cleaned)

    hindi_text = " ".join([str(title or ""), str(description or "")])
    roman_words = _romanized_hindi_variants(hindi_text)
    for word in roman_words:
        add(word, romanized)
    if len(roman_words) >= 2:
        add(" ".join(roman_words[:2]), romanized)

    for tag in (raw_tags or []):
        is_roman = any(word in _ROMAN_ONLY_VALUES for word in str(tag).lower().split())
        add(tag, romanized if is_roman else english)

    entity_words = [
        w for w in re.split(r"[^A-Za-z0-9]+", _english_entity(english_entity))
        if w and w.lower() not in _STOPWORDS
    ]
    for word in entity_words:
        add(word, english)
    if len(entity_words) >= 2:
        add(" ".join(entity_words[:2]), english)
        add(" ".join(entity_words[:3]), english)
    for match in re.findall(r"\b[A-Z][a-zA-Z0-9]{2,}\b", fact_text):
        add(match, english)
    if niche:
        add(niche.replace("#", ""), english)

    if entity_words:
        base = entity_words[0].lower()
        for suffix in ("kahani", "hindi", "facts", "story", "explained", "sach"):
            phrase = f"{base} {suffix}"
            if len(phrase) <= MAX_BACKEND_TAG_CHARS:
                add(phrase, romanized if suffix in {"kahani", "sach"} else english)
    for word in roman_words[:2]:
        for suffix in ("kahani", "hindi", "facts"):
            phrase = f"{word} {suffix}"
            if len(phrase) <= MAX_BACKEND_TAG_CHARS:
                add(phrase, romanized)

    # Interleave English and Romanized Hindi variants so both are represented.
    ordered: list[str] = []
    idx_e = idx_r = 0
    while len(ordered) < MAX_BACKEND_TAGS and (idx_e < len(english) or idx_r < len(romanized)):
        if idx_e < len(english):
            ordered.append(english[idx_e])
            idx_e += 1
        if len(ordered) < MAX_BACKEND_TAGS and idx_r < len(romanized):
            ordered.append(romanized[idx_r])
            idx_r += 1
    # Fallback for topics with sparse Hindi/English dictionary coverage.
    for tag in candidates:
        if len(ordered) >= MIN_BACKEND_TAGS:
            break
        if tag not in ordered:
            ordered.append(tag)
    ordered = ordered[:MAX_BACKEND_TAGS]
    total = sum(len(tag) for tag in ordered)
    while total >= MAX_BACKEND_TAG_TOTAL and len(ordered) > MIN_BACKEND_TAGS:
        total -= len(ordered.pop())
    return ordered


def build_youtube_metadata(
    draft: dict[str, Any],
    *,
    idea: dict[str, Any] | None = None,
    niche: str = "",
) -> dict[str, Any]:
    """Produce sanitized title, structured description, hashtags and backend tags."""
    draft = draft if isinstance(draft, dict) else {}
    idea = idea if isinstance(idea, dict) else {}
    metadata = draft.get("metadata") if isinstance(draft.get("metadata"), dict) else {}
    packet = metadata.get("fact_packet") if isinstance(metadata.get("fact_packet"), dict) else {}
    english_entity = _english_entity(
        idea.get("title") or packet.get("topic") or draft.get("title") or ""
    )
    fact_text = " ".join(
        _clean_text(fact.get("statement") or fact.get("text") or "")
        for fact in (packet.get("facts") or [])
        if isinstance(fact, dict)
    )
    raw_title = draft.get("title") or idea.get("title") or "Klipr Short"
    title = sanitize_youtube_title(raw_title)
    hashtags = build_hashtags(
        draft.get("tags") or [],
        english_entity=english_entity,
        fact_text=fact_text,
        niche=niche,
    )
    description = build_youtube_description(
        draft.get("description") or "",
        title=title,
        english_entity=english_entity,
        fact_packet=packet,
        source_urls=metadata.get("source_urls"),
        niche=niche,
        hashtags=hashtags,
    )
    backend_tags = sanitize_backend_tags(
        draft.get("tags") or [],
        title=title,
        english_entity=english_entity,
        fact_text=fact_text,
        description=description,
        niche=niche,
    )
    return {
        "title": title,
        "description": description,
        "hashtags": hashtags,
        "tags": backend_tags,
    }

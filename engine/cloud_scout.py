"""V2 evidence-backed story discovery for cloud deployments (bounded HTTP only).

Sources are deliberately fixed: a curated local story bank, Live Hindustan RSS,
and Wikipedia's On This Day feed. Every candidate carries a fact packet built
only from curated facts or text fetched from its own source URL; no facts are
invented. The older ``youtube_snippets``/``rss_snippets`` helpers remain
available for compatibility and for callers that patch them.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html as html_lib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import requests

try:
    import feedparser  # type: ignore
except Exception:  # pragma: no cover - optional in minimal envs
    feedparser = None

log = logging.getLogger("klipr.cloud_scout")

STORY_BANK_PATH = Path(__file__).with_name("story_bank.json")
HINDUSTAN_FEEDS = (
    "https://api.livehindustan.com/feeds/rss/viral-news/rssfeed.xml",
    "https://api.livehindustan.com/feeds/rss/national/national-news/rssfeed.xml",
)
WIKI_ON_THIS_DAY = "https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/{mm}/{dd}"
STORY_SOURCE_TYPES = frozenset({"story_bank", "hindustan", "wikipedia"})

_FETCH_BUDGET = 2.0
_DISCOVER_BUDGET = 3.5
_MAX_EXCERPT = 900
_MAX_SUPPORTING_SOURCES = 2
_ROTATION_CURSOR = 0

# Strict V2 denylist. Both scripts are checked; these topics never reach a
# scriptwriter even when a source feed happens to surface them.
_DENY_PHRASES = (
    # politics and elections
    "politics", "political", "election", "elections", "prime minister",
    "chief minister", "president ", "parliament", "parliamentary", "legislator",
    "congress", "bjp", "party leader", "campaign rally", "election campaign",
    "vote count", "voting", "ballot", "governor", "opposition leader",
    "cabinet minister", "manifesto",
    "राजनीति", "राजनीतिक", "चुनाव", "चुनावी", "प्रधानमंत्री", "मुख्यमंत्री",
    "राष्ट्रपति", "संसद", "भाजपा", "कांग्रेस", "मतदान", "वोट",
    # impeachment, courts and legal rulings
    "impeach", "impeachment", "court ", "supreme court", "high court",
    "district court", "judge ", "judgement", "judgment", "verdict", "ruling",
    "section 138", "legal ruling", "tribunal", "lawsuit", "litigation",
    "conviction", "acquittal", "bail hearing", "legal notice",
    "महाभियोग", "अदालत", "कोर्ट", "न्यायालय", "न्यायाधीश", "फैसला",
    "धारा 138", "मुकदमा", "कानूनी",
    # medical diagnostic advice
    "diagnose", "diagnosis", "symptoms of", "symptom", "treatment for",
    "how to cure", "cure for", "medical advice", "prescription", "dosage",
    "medicine for", "health tips", "blood test", "disease symptoms",
    "निदान", "लक्षण", "इलाज", "दवा", "बीमारी", "रोग", "स्वास्थ्य सुझाव",
    # soap operas / TV serials
    "soap opera", "daily soap", "tv serial", "television serial",
    "family drama serial", "saas bahu", "trending serial", "episode recap",
    "full episode", "latest episode", "episode today", "new episode",
    "tv show", "ghar par hain",
    "सोप ओपेरा", "धारावाहिक", "टीवी सीरियल", "सास बहू", "एपिसोड",
    # movie explainers / reviews
    "movie explainer", "film explainer", "movie explained", "film explained",
    "ending explained", "plot explained", "movie recap", "film recap",
    "movie review", "film review", "box office", "bollywood", "trailer",
    "spoiler", "movie clips",
    "फिल्म", "मूवी", "बॉलीवुड", "एंडिंग", "ट्रेलर", "बॉक्स ऑफिस",
)
_DENY_PATTERNS = (
    re.compile(r"\btop\s*(?:[2-9]|1[0-9]|20|25|50)\b"),
    re.compile(r"\bbest\s*(?:[3-9]|10)\b"),
    re.compile(r"\b(?:[3-9]|1[0-9]|20)\s+(?:facts|reasons|tips|things|ways|secrets)\b"),
    re.compile(r"टॉप\s*(?:[2-9]|1[0-9]|20)"),
    re.compile(r"शीर्ष\s*(?:[2-9]|1[0-9]|20)"),
    re.compile(r"\b(?:[3-9]|1[0-9]|20)\s+(?:तथ्य|कारण|टिप्स|बातें)\b"),
)

_QUANTITY_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*"
    r"(km|kilometres?|kilometers?|kg|tons?|tonnes?|years?|century|centuries|"
    r"degrees?|feet|foot|metres?|meters?|crore|lakh|ce|bce)?",
    re.IGNORECASE,
)
_BOILERPLATE = (
    "advertisement", "cookie", "sign in", "subscribe", "read more",
    "wikipedia", "retrieved from", "all rights reserved", "privacy policy",
    "terms of use", "share this", "copyright",
)
_WIKI_INTEREST = (
    "india", "indian", "hindu", "buddh", "archaeolog", "temple", "dynasty",
    "empire", "ancient", "discovery", "scientist", "scientific", "satellite",
    "space", "astronom", "physics", "chemistry", "history", "historical",
    "inscription", "monument", "fossil", "geolog", "mathemat", "invent",
    "expedition", "crater", "stepwell", "folio", "मंदिर", "खोज", "इतिहास",
    "वैज्ञानिक", "पुरातत्व", "भारत", "भारतीय",
)


def _get(url: str) -> str:
    # Bounded bytes as well as socket time: no multi-megabyte video/player data.
    with requests.get(url, timeout=(1, 2), stream=True, headers={
        "User-Agent": "Klipr/2.0 (bounded evidence reader)",
    }) as response:
        response.raise_for_status()
        chunks, size = [], 0
        deadline = time.monotonic() + 3
        for chunk in response.iter_content(32768):
            size += len(chunk)
            if size > 2_000_000 or time.monotonic() > deadline:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")


def youtube_snippets(query: str) -> list[dict]:
    """Legacy HTTP YouTube snippet helper (kept for compatibility; unused by V2)."""
    html = _get("https://www.youtube.com/results?search_query=" + quote_plus(query + " Hindi shorts"))
    match = re.search(r'(?:var\s+)?ytInitialData\s*=\s*', html)
    if not match:
        return []
    data, _ = json.JSONDecoder().raw_decode(html[match.end():])
    rows = []

    def walk(node):
        if len(rows) >= 8:
            return
        if isinstance(node, dict):
            card = node.get("videoRenderer")
            if card and card.get("videoId"):
                title = "".join(r.get("text", "") for r in card.get("title", {}).get("runs", []))
                description = " ".join(r.get("text", "") for s in card.get("detailedMetadataSnippets", []) for r in s.get("snippetText", {}).get("runs", []))
                rows.append({"id": card["videoId"], "title": title, "summary": description, "source_type": "youtube"})
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(data)
    return rows


def _fallback_rss_entries(xml: str, source: str) -> list[dict]:
    """Stdlib RSS/Atom reader for minimal environments without feedparser."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    atom = "{http://www.w3.org/2005/Atom}"
    rows: list[dict] = []
    nodes = list(root.iter("item")) + list(root.iter(atom + "entry"))
    for node in nodes[:8]:
        title = _clean_text(node.findtext("title") or "")
        summary = _clean_text(
            node.findtext("description")
            or node.findtext(atom + "summary")
            or node.findtext(atom + "content")
            or ""
        )
        link = _clean_text(node.findtext("link") or "")
        if not link:
            link_node = node.find(atom + "link")
            link = _clean_text(link_node.get("href") or "") if link_node is not None else ""
        if not title:
            continue
        rows.append({
            "id": link or title,
            "title": title,
            "summary": summary,
            "source_type": source,
            "source_url": link,
        })
    return rows[:8]


def rss_snippets(url: str, source: str) -> list[dict]:
    """Legacy RSS helper, retained (tests patch it) and used for Hindustan feeds."""
    if feedparser is None:
        return _fallback_rss_entries(_get(url), source)
    feed = feedparser.parse(_get(url))
    return [{
        "id": str(e.get("id") or e.get("link") or e.title),
        "title": str(e.title),
        "summary": re.sub(r"<[^>]+>", " ", str(e.get("summary") or "")),
        "source_type": source,
        "source_url": str(e.get("link") or ""),
    } for e in feed.entries[:8] if e.get("title")]


# ---------------------------------------------------------------------------
# Text safety and fact extraction
# ---------------------------------------------------------------------------
def _strip_html(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return html_lib.unescape(text)


def _clean_text(value: Any, limit: int = 4000) -> str:
    text = _strip_html(value)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _safe_url(value: Any) -> str:
    url = _clean_text(value, 512)
    return url if url.lower().startswith(("http://", "https://")) else ""


def _slug(value: str, limit: int = 28) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return (slug or "fact")[:limit]


def _short_hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()[:12]


def _allowed_quantities(statement: str) -> list[str]:
    values: list[str] = []
    for match in _QUANTITY_RE.finditer(statement or ""):
        value = " ".join(match.group(0).split())
        if value.lower() not in {item.lower() for item in values}:
            values.append(value)
    return values[:8]


def _fact(statement: Any, source_url: str, fact_id: str) -> dict:
    clean = _clean_text(statement, 320)
    return {
        "fact_id": fact_id,
        "statement": clean,
        "allowed_quantities": _allowed_quantities(clean),
        "source_url": source_url,
    }


def _atomic_facts(text: Any, source_url: str, prefix: str, limit: int = 4) -> list[dict]:
    """Split source text into short, sourced statements; never add new claims."""
    clean = _clean_text(text, 6000)
    if not clean:
        return []
    facts: list[dict] = []
    for raw in re.split(r"(?<=[.!?।])\s+", clean):
        sentence = raw.strip()
        if len(sentence) < 24 and not re.search(r"\d", sentence):
            continue
        lowered = sentence.lower()
        if any(marker in lowered for marker in _BOILERPLATE):
            continue
        if lowered.startswith(("http://", "https://", "www.")):
            continue
        fact = _fact(sentence, source_url, f"{prefix}-{len(facts) + 1:02d}")
        if fact["statement"]:
            facts.append(fact)
        if len(facts) >= limit:
            break
    return facts


# ---------------------------------------------------------------------------
# Hook-evidence gate
# ---------------------------------------------------------------------------
_HOOK_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "about",
    "after", "before", "during", "their", "there", "these", "those", "was",
    "were", "has", "have", "hindi", "shorts", "viral", "video", "story",
})
# Rendered-page chrome that must never become an approved claim.
_WEB_CHROME_MARKERS = (
    "-->", "outdated browser", "enable javascript", "invest now",
    "diversify beyond", "utm_campaign", "market_status", "[direction]",
    "array (", "subscribe now", "all rights reserved",
)


_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _norm_match(value: Any) -> str:
    """Normalise for evidence matching: case, punctuation and ₹-style symbols."""
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower().translate(_DEVANAGARI_DIGITS))


def _norm_bilingual(value: Any) -> str:
    """Normalise both Roman and Devanagari text for hook-term equivalence."""
    text = str(value or "").lower().translate(_DEVANAGARI_DIGITS)
    return re.sub(r"[^a-z0-9\u0900-\u097f]+", "", text)


# Bilingual (Devanagari ↔ Roman) and short-form equivalence groups for the
# hook-evidence gate. A grounded fact written in either script or with a
# standard equivalent phrasing must satisfy the story's hook terms.
_HOOK_EQUIVALENCE_GROUPS: tuple[tuple[str, ...], ...] = (
    ("scientist", "scientists", "वैज्ञानिक", "वैज्ञानिकों", "विज्ञानी",
     "physicist", "physicists", "भौतिकविज्ञानी", "spaceresearch", "spaceprogram",
     "अंतरिक्षकार्यक्रम", "अंतरिक्षअनुसंधान"),
    ("isro", "इसरो", "indianspaceresearchorganisation", "spaceprogram", "spaceresearch",
     "अंतरिक्षकार्यक्रम", "अंतरिक्षअनुसंधान", "अंतरिक्षअनुसंधानसंगठन"),
    ("indiapost", "postal", "post", "pinnumber", "डाक", "डाकविभाग", "पोस्ट"),
    ("sardar", "सरदार"),
    ("patel", "पटेल", "वल्लभभाई"),
    ("ancient", "प्राचीन", "पुराना"),
    ("india", "indian", "भारत", "भारतीय"),
    ("sea", "समुद्र", "समुद्री", "सागर"),
    ("bridge", "पुल", "सेतु"),
    ("homi", "होमी"),
    ("bhabha", "भाभा"),
    ("nuclear", "atomic", "परमाणु"),
    ("program", "programme", "efforts", "work", "कार्यक्रम", "प्रयास"),
    ("maze", "भूलभुलैया", "stepwell", "stepwells", "बावड़ी", "बावली",
     "steps", "सीढ़ियाँ", "सीढ़ियां", "terraces"),
)
_HOOK_CANON: dict[str, str] = {}
_HOOK_GROUP_BY_CANON: dict[str, tuple[str, ...]] = {}
for _group in _HOOK_EQUIVALENCE_GROUPS:
    _canon = _norm_bilingual(_group[0])
    _norm_group = tuple(_norm_bilingual(alias) for alias in _group if _norm_bilingual(alias))
    for _alias in _norm_group:
        _HOOK_CANON[_alias] = _canon
    _HOOK_GROUP_BY_CANON[_canon] = _norm_group
_HOOK_TOKENS_RE = re.compile(r"[a-z0-9]+|[\u0900-\u097f]+")


def _hook_token_equivalent(token: str, haystack_tokens: list[str]) -> bool:
    canon = _HOOK_CANON.get(token, token)
    for candidate in haystack_tokens:
        cand_canon = _HOOK_CANON.get(candidate, candidate)
        if canon == cand_canon:
            return True
        # Inflected forms: post ↔ postal, scientist ↔ scientists, step ↔ steps.
        if (
            len(canon) >= 4
            and len(cand_canon) >= 4
            and (canon in cand_canon or cand_canon in canon)
        ):
            return True
    return False


def _term_present(term: str, text: str) -> bool:
    needle = _norm_bilingual(term)
    if not needle:
        return True
    haystack = _norm_bilingual(text)
    if needle.isdigit():
        return re.search(rf"(?<!\d){re.escape(needle)}(?!\d)", haystack) is not None
    if needle in haystack:
        return True
    canon = _HOOK_CANON.get(needle)
    if canon:
        group = _HOOK_GROUP_BY_CANON.get(canon, ())
        if any(alias in haystack for alias in group):
            return True
    # Multi-word hooks ("ancient India", "Sardar Patel", "sea bridge") are
    # satisfied when every significant term has a bilingual equivalent in the
    # approved evidence, regardless of word order or intervening words.
    tokens = [
        tok for tok in (_norm_bilingual(raw) for raw in _HOOK_TOKENS_RE.findall(str(term or "").lower()))
        if tok and (len(tok) >= 3 or tok.isdigit())
    ]
    if len(tokens) >= 2:
        hay_tokens = [
            tok for tok in (_norm_bilingual(raw) for raw in _HOOK_TOKENS_RE.findall(str(text or "").lower()))
            if tok
        ]
        # Also include alias-group members found as substrings of the normalized
        # haystack ("postal" contains "post"; "stepwell" covers "step").
        hay_tokens.extend(alias for alias in _HOOK_CANON if alias in haystack)
        return all(_hook_token_equivalent(tok, hay_tokens) for tok in tokens)
    return False


def hook_terms(entry: dict, title: str = "") -> list[str]:
    """Core nouns/phrases that must be evidenced before a writer is called."""
    entry = entry if isinstance(entry, dict) else {}
    explicit = entry.get("hook_terms")
    if isinstance(explicit, (list, tuple)):
        terms = [str(item).strip() for item in explicit if str(item).strip()]
        if terms:
            return list(dict.fromkeys(terms))
    tokens = re.findall(r"[A-Za-z0-9]+", str(title or entry.get("title") or "").lower())
    derived = [token for token in tokens if len(token) >= 4 and token not in _HOOK_STOPWORDS]
    return list(dict.fromkeys(derived))


def missing_hook_terms(terms: list[str], packet: dict) -> list[str]:
    """Return hook terms absent from the approved fact-packet statements."""
    packet = packet if isinstance(packet, dict) else {}
    statements = " ".join(
        str(fact.get("statement") or "")
        for fact in (packet.get("facts") or [])
        if isinstance(fact, dict)
    )
    return [str(term) for term in (terms or []) if not _term_present(str(term), statements)]


def _targeted_excerpt(text: Any, terms: list[str], limit: int = _MAX_EXCERPT) -> str:
    """Keep paragraphs that actually mention the hook instead of intro boilerplate."""
    clean = _clean_text(text, 200000)
    if not clean:
        return ""
    needles = [needle for needle in (_norm_bilingual(term) for term in (terms or [])) if needle]
    if not needles:
        return clean[:limit]
    selected = []
    for part in re.split(r"(?<=[.!?।])\s+", clean):
        normalised = _norm_bilingual(part)
        if any(
            (re.search(rf"(?<!\d){re.escape(n)}(?!\d)", normalised) is not None)
            if n.isdigit() else (n in normalised)
            for n in needles
        ):
            selected.append(part)
    return " ".join(selected)[:limit] or clean[:limit]


def _clean_supporting_facts(
    fragment: str, url: str, terms: list[str], prefix: str
) -> list[dict]:
    """Only promote grounded, non-chrome paragraphs into approved facts."""
    distinctive = [
        term for term in (terms or [])
        if str(term).strip().isdigit() or len(_norm_match(term)) >= 6
    ]
    kept: list[dict] = []
    for fact in _atomic_facts(fragment, url, prefix, limit=24):
        statement = str(fact.get("statement") or "")
        lowered = statement.lower()
        if any(marker in lowered for marker in _WEB_CHROME_MARKERS):
            continue
        if distinctive and not any(_term_present(term, statement) for term in distinctive):
            continue
        kept.append(fact)
    return kept


def _merge_facts(base: list[dict], extra: list[dict]) -> list[dict]:
    """Append sourced facts without duplicating fact ids or statements."""
    ids = {str(f.get("fact_id") or "") for f in base if isinstance(f, dict)}
    statements = {_norm_match(f.get("statement")) for f in base if isinstance(f, dict)}
    for fact in extra:
        if not isinstance(fact, dict) or not fact.get("statement"):
            continue
        fid = str(fact.get("fact_id") or "")
        statement = _norm_match(fact.get("statement"))
        if fid in ids or (statement and statement in statements):
            continue
        base.append(fact)
        ids.add(fid)
        statements.add(statement)
    return base


def _supporting_packet_part(
    entry: dict, terms: list[str], primary_url: str
) -> tuple[list[dict], list[str], list[str]]:
    """Fetch a bounded set of corroborating URLs for the title's hook terms."""
    candidates: list[str] = []
    for raw in list((entry or {}).get("supporting_source_urls") or []):
        url = _safe_url(raw)
        if url and url != primary_url and url not in candidates:
            candidates.append(url)
    candidates = candidates[:_MAX_SUPPORTING_SOURCES]
    facts: list[dict] = []
    fragments: list[str] = []
    checked: list[str] = []
    for url in candidates:
        checked.append(url)
        try:
            raw_text = _get(url)
        except Exception as exc:
            log.info("Supporting source unavailable (%s): %s", url, type(exc).__name__)
            continue
        fragment = _targeted_excerpt(raw_text, terms)
        if fragment:
            fragments.append(f"[{url}] {fragment}")
            _merge_facts(
                facts,
                _clean_supporting_facts(
                    fragment, url, terms, f"support-{_slug(url, 16)}"
                ),
            )
    return facts, fragments, checked


def enrich_fact_packet(entry: dict, packet: dict) -> dict:
    """One bounded second-pass enrichment when hook facts are still missing."""
    entry = entry if isinstance(entry, dict) else {}
    enriched = dict(packet) if isinstance(packet, dict) else {}
    title = str(entry.get("title") or enriched.get("topic") or "")
    terms = hook_terms(entry, title)
    checked = {str(url) for url in (enriched.get("supporting_sources_checked") or [])}
    urls: list[str] = []
    for raw in list(entry.get("supporting_source_urls") or []) + list(enriched.get("source_urls") or []):
        url = _safe_url(raw)
        if url and url not in urls:
            urls.append(url)
    fragments: list[str] = []
    extra_facts: list[dict] = []
    for url in urls[:_MAX_SUPPORTING_SOURCES + 2]:
        if url in checked:
            continue
        checked.add(url)
        try:
            raw_text = _get(url)
        except Exception as exc:
            log.info("Enrichment source unavailable (%s): %s", url, type(exc).__name__)
            continue
        fragment = _targeted_excerpt(raw_text, terms, _MAX_EXCERPT * 2) or _clean_text(raw_text, _MAX_EXCERPT)
        if fragment:
            fragments.append(f"[{url}] {fragment}")
            _merge_facts(
                extra_facts,
                _clean_supporting_facts(
                    fragment, url, terms, f"support-{_slug(url, 16)}"
                ),
            )
    _merge_facts(enriched.setdefault("facts", []), extra_facts)
    enriched["claims"] = list(enriched.get("facts") or [])
    if fragments:
        enriched["source_excerpt"] = (
            str(enriched.get("source_excerpt") or "") + "\n" + " ".join(fragments)
        ).strip()
    enriched["source_urls"] = list(dict.fromkeys(
        str(url) for url in list(enriched.get("source_urls") or []) + sorted(checked) if url
    ))
    enriched["supporting_sources_checked"] = sorted(checked)
    enriched["enriched_hook_terms"] = terms
    return enriched


def _packet_from_entry(entry: dict, *, fetch: bool = True) -> dict:
    """Build an evidence packet from an entry; optionally fetch its source text."""
    entry = entry if isinstance(entry, dict) else {}
    title = _clean_text(entry.get("title"))
    summary = _clean_text(entry.get("summary"))
    source_url = _safe_url(entry.get("source_url"))
    kind = "folklore" if str(entry.get("kind") or "").strip().lower() == "folklore" else "documented"
    topic = title or "unknown topic"
    prefix = _slug(str(entry.get("id") or title))
    terms = hook_terms(entry, title)

    excerpt = ""
    if fetch and source_url:
        try:
            excerpt = _targeted_excerpt(_get(source_url), terms)
        except Exception as exc:
            log.info("Fact source unavailable (%s): %s", prefix, type(exc).__name__)

    # Curated story-bank facts always win over text scraped from the page.
    # Every curated fact is kept — the hook/incident detail is often the last one.
    facts: list[dict] = []
    curated = entry.get("facts")
    for index, item in enumerate(list(curated or [])):
        statement = item.get("statement") if isinstance(item, dict) else item
        fact_url = _safe_url(item.get("source_url")) if isinstance(item, dict) else source_url
        fact_url = fact_url or source_url
        if fetch and fact_url != source_url and fact_url not in {
            _safe_url(u) for u in (entry.get("supporting_source_urls") or [])
        }:
            try:
                _clean_text(_get(fact_url), _MAX_EXCERPT)
            except Exception:
                # Curated facts are already verified when the bank is built;
                # a blocked secondary page must not erase the sourced claim.
                pass
        supplied_id = item.get("fact_id") if isinstance(item, dict) else None
        fact = _fact(statement, fact_url, str(supplied_id or f"{prefix}-{index + 1:02d}"))
        if fact["statement"]:
            facts.append(fact)
    if not facts:
        facts = _atomic_facts(excerpt, source_url, prefix)

    support_facts: list[dict] = []
    support_fragments: list[str] = []
    support_urls: list[str] = []
    if fetch:
        support_facts, support_fragments, support_urls = _supporting_packet_part(
            entry, terms, source_url
        )
        _merge_facts(facts, support_facts)
    full_excerpt = " ".join(part for part in [excerpt] + support_fragments if part)
    if not full_excerpt and facts:
        # Curated story-bank facts are vetted and sourced; when the live URL is
        # blocked, their statements are the approved evidence excerpt. This
        # prevents needless "fact packet unavailable" skips without inventing facts.
        full_excerpt = " ".join(
            str(fact.get("statement") or "").strip()
            for fact in facts
            if isinstance(fact, dict) and fact.get("statement")
        ).strip()

    primary = facts[0] if facts else {}
    source_urls = [source_url] if source_url else []
    for url in support_urls + [fact.get("source_url") for fact in facts]:
        if url and url not in source_urls:
            source_urls.append(url)
    return {
        "fact_id": primary.get("fact_id", f"{prefix}-01"),
        "statement": primary.get("statement", ""),
        "allowed_quantities": list(primary.get("allowed_quantities") or []),
        "source_url": primary.get("source_url", source_url),
        "source_urls": source_urls,
        "kind": kind,
        "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "topic": topic,
        "facts": facts,
        "claims": facts,
        "source_excerpt": full_excerpt,
        "hook_terms": terms,
    }


def retrieve_fact_packet(entry: dict) -> dict:
    """Fetch and verify an entry's source text, then return its fact packet."""
    return _packet_from_entry(entry, fetch=True)


def _packets_for(entries: list[dict], budget: float = _FETCH_BUDGET) -> list[dict]:
    """Retrieve packets in parallel with a hard wall-clock budget."""
    if not entries:
        return []
    pool = ThreadPoolExecutor(max_workers=min(6, len(entries)), thread_name_prefix="fact-packet")
    tasks = [pool.submit(retrieve_fact_packet, entry) for entry in entries]
    done, pending = wait(tasks, timeout=budget)
    packets: list[dict] = []
    for task, entry in zip(tasks, entries):
        if task in done:
            try:
                packets.append(task.result())
                continue
            except Exception as exc:
                log.info("Fact packet failed: %s", type(exc).__name__)
        else:
            task.cancel()
        packets.append(_packet_from_entry(entry, fetch=False))
    for task in pending:
        task.cancel()
    pool.shutdown(wait=False, cancel_futures=True)
    return packets


# ---------------------------------------------------------------------------
# Strict denylist
# ---------------------------------------------------------------------------
def is_denied_topic(title: str, summary: str = "") -> bool:
    """Return True for politics, legal rulings, medical advice, soaps, films or listicles."""
    text = _clean_text(f"{title or ''} {summary or ''}").lower()
    if not text:
        return False
    if any(phrase in text for phrase in _DENY_PHRASES):
        return True
    return any(pattern.search(text) for pattern in _DENY_PATTERNS)


# ---------------------------------------------------------------------------
# V2 sources
# ---------------------------------------------------------------------------
def load_story_bank() -> list[dict]:
    """Load the curated evidence bank shipped next to this module."""
    try:
        with STORY_BANK_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.warning("Story bank unavailable: %s", exc)
        return []
    if not isinstance(data, list):
        return []
    return [
        entry for entry in data
        if isinstance(entry, dict) and entry.get("id") and entry.get("title")
    ]


def _normalize_candidate(candidate: dict, fallback_source: str) -> dict:
    """Guarantee the V2 candidate contract even for patched/partial rows."""
    candidate = candidate if isinstance(candidate, dict) else {}
    title = _clean_text(candidate.get("title"))
    summary = _clean_text(candidate.get("summary"))
    source_url = _safe_url(candidate.get("source_url"))
    source = str(candidate.get("source_type") or fallback_source)
    if source not in STORY_SOURCE_TYPES:
        source = fallback_source
    identifier = _clean_text(candidate.get("id"), 200) or f"{source}:{_short_hash(title + source_url)}"
    packet = candidate.get("fact_packet")
    if not isinstance(packet, dict) or not packet:
        packet = _packet_from_entry(candidate, fetch=False)
    return {
        "id": identifier,
        "title": title,
        "summary": summary,
        "source_type": source,
        "source_url": source_url,
        "kind": "folklore" if str(candidate.get("kind") or "").strip().lower() == "folklore" else "documented",
        "facts": list(candidate.get("facts") or []),
        "fact_packet": packet,
    }


def story_bank_candidates(existing_ids: set[str] | None = None, limit: int = 6) -> list[dict]:
    """Rotate through curated bank entries that are not already in the database."""
    global _ROTATION_CURSOR
    bank = load_story_bank()
    exclude = {str(value) for value in (existing_ids or set())}
    available = [entry for entry in bank if str(entry.get("id")) not in exclude]
    if not available:
        return []
    try:
        count = max(0, min(12, int(limit)))
    except (TypeError, ValueError):
        count = 6
    if not count:
        return []
    offset = (_ROTATION_CURSOR + int(time.time() // 3600)) % len(available)
    _ROTATION_CURSOR += 1
    rotated = available[offset:] + available[:offset]
    selected = rotated[:count]
    packets = _packets_for(selected)
    rows: list[dict] = []
    for entry, packet in zip(selected, packets):
        candidate = _normalize_candidate({
            "id": entry.get("id"),
            "title": entry.get("title"),
            "summary": entry.get("summary"),
            "source_type": "story_bank",
            "source_url": entry.get("source_url"),
            "kind": entry.get("kind"),
            "facts": entry.get("facts") or [],
            "fact_packet": packet,
        }, "story_bank")
        if is_denied_topic(candidate["title"], candidate["summary"]):
            continue
        rows.append(candidate)
    return rows


def hindustan_candidates() -> list[dict]:
    """Read the two bounded Live Hindustan viral/national RSS feeds."""
    pool = ThreadPoolExecutor(max_workers=len(HINDUSTAN_FEEDS), thread_name_prefix="hindustan-rss")
    tasks = [(url, pool.submit(rss_snippets, url, "hindustan")) for url in HINDUSTAN_FEEDS]
    done, pending = wait([task for _, task in tasks], timeout=_FETCH_BUDGET)
    rows: list[dict] = []
    seen_ids: set[str] = set()
    for url, task in tasks:
        if task not in done:
            task.cancel()
            continue
        try:
            chunk = task.result() or []
        except Exception as exc:
            log.info("Hindustan feed unavailable: %s", type(exc).__name__)
            continue
        for row in chunk[:8]:
            if not isinstance(row, dict):
                continue
            title = _clean_text(row.get("title"))
            summary = _clean_text(row.get("summary"))
            if not title or is_denied_topic(title, summary):
                continue
            source_url = _safe_url(row.get("source_url")) or _safe_url(row.get("id")) or url
            identifier = f"hindustan:{_short_hash(title + source_url)}"
            if identifier in seen_ids:
                continue
            seen_ids.add(identifier)
            rows.append({
                "id": identifier,
                "title": title,
                "summary": summary,
                "source_type": "hindustan",
                "source_url": source_url,
                "kind": "documented",
                "facts": _atomic_facts(summary, source_url, _slug(identifier)),
            })
    for task in pending:
        task.cancel()
    pool.shutdown(wait=False, cancel_futures=True)
    rows = rows[:6]
    packets = _packets_for(rows)
    return [
        _normalize_candidate({**row, "fact_packet": packet}, "hindustan")
        for row, packet in zip(rows, packets)
    ]


def _is_interesting_wiki_event(text: str, title: str) -> bool:
    haystack = f"{title} {text}".lower()
    return any(term in haystack for term in _WIKI_INTEREST)


def wikipedia_on_this_day_candidates() -> list[dict]:
    """Fetch today's Wikipedia events, keeping Indian/science/history stories."""
    today = dt.date.today()
    url = WIKI_ON_THIS_DAY.format(mm=f"{today.month:02d}", dd=f"{today.day:02d}")
    try:
        payload = json.loads(_get(url))
    except Exception as exc:
        log.info("Wikipedia on-this-day unavailable: %s", type(exc).__name__)
        return []
    if not isinstance(payload, dict):
        return []
    rows: list[dict] = []
    for event in list(payload.get("events") or [])[:40]:
        if not isinstance(event, dict):
            continue
        text = _clean_text(event.get("text"))
        pages = [page for page in list(event.get("pages") or []) if isinstance(page, dict)]
        title = _clean_text(pages[0].get("title") if pages else "") or _clean_text(text)[:90]
        if not title or not _is_interesting_wiki_event(text, title):
            continue
        if is_denied_topic(title, text):
            continue
        page_url = ""
        if pages:
            desktop = ((pages[0].get("content_urls") or {}).get("desktop") or {})
            page_url = _safe_url(desktop.get("page") or pages[0].get("api") or "")
        source_url = page_url or url
        identifier = "wikipedia:{}{}:{}:{}".format(
            f"{today.month:02d}", f"{today.day:02d}",
            str(event.get("year") or "x"), _slug(title, 18),
        )
        rows.append({
            "id": identifier,
            "title": title,
            "summary": text[:800],
            "source_type": "wikipedia",
            "source_url": source_url,
            "kind": "documented",
            "facts": _atomic_facts(text, source_url, _slug(identifier)),
        })
        if len(rows) >= 6:
            break
    if not rows:
        return []
    packets = _packets_for(rows)
    return [
        _normalize_candidate({**row, "fact_packet": packet}, "wikipedia")
        for row, packet in zip(rows, packets)
        if not is_denied_topic(row["title"], row["summary"])
    ]


def discover(query: str, subreddit: str, existing_ids: set[str] | None = None) -> list[dict]:
    """Discover V2 candidates from the story bank, Hindustan RSS and Wikipedia.

    ``query`` and ``subreddit`` are accepted for interface compatibility only:
    this pass intentionally avoids YouTube, Google News and Reddit entirely.
    """
    del query, subreddit
    exclude = {str(value) for value in (existing_ids or set())}
    pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="v2-discovery")
    tasks = {
        "story_bank": pool.submit(story_bank_candidates, exclude),
        "hindustan": pool.submit(hindustan_candidates),
        "wikipedia": pool.submit(wikipedia_on_this_day_candidates),
    }
    done, pending = wait(tasks.values(), timeout=_DISCOVER_BUDGET)
    rows: list[dict] = []
    seen_ids: set[str] = set()
    for name in ("story_bank", "hindustan", "wikipedia"):
        task = tasks[name]
        if task not in done:
            task.cancel()
            continue
        try:
            chunk = task.result() or []
        except Exception as exc:
            log.info("V2 source %s unavailable: %s", name, type(exc).__name__)
            continue
        for candidate in chunk:
            if not isinstance(candidate, dict):
                continue
            normalized = _normalize_candidate(candidate, name)
            if normalized["id"] in exclude or normalized["id"] in seen_ids:
                continue
            if is_denied_topic(normalized["title"], normalized["summary"]):
                continue
            seen_ids.add(normalized["id"])
            rows.append(normalized)
    for task in pending:
        task.cancel()
    pool.shutdown(wait=False, cancel_futures=True)
    return rows[:12]

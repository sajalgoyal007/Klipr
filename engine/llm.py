"""Script generation and quality scoring through OpenAI-compatible LLMs.

Zero-cost configuration, fully backward compatible with v1:

  LLM_BASE_URL / LLM_API_KEY / LLM_MODEL   primary endpoint (any provider)
  GROQ_API_KEY   (optional)                auto-adds Groq
  GEMINI_API_KEY (optional)                auto-adds Gemini OpenAI compatibility

Supported out of the box:
  • Groq          https://api.groq.com/openai/v1
  • Gemini        https://generativelanguage.googleapis.com/v1beta/openai
  • OpenRouter    https://openrouter.ai/api/v1   (has free models)
  • Ollama        http://localhost:11434/v1      (no key, fully local)
  • LM Studio     http://localhost:1234/v1

URLs are normalized, so `/chat/completions` is appended exactly once regardless
of whether the base URL already contains it or has a trailing slash. BOMs,
quotes and stray whitespace are stripped from env values. If one provider
fails, the next configured provider is tried automatically. If a provider
retires a model ID (HTTP 404), its `/models` endpoint is queried and the request
is retried with a chat model the key can actually access. When no LLM responds,
the built-in four-act Hindi story writer keeps the pipeline at $0.
"""

from __future__ import annotations

import functools
import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import requests

from config import CFG, Config
from hindi import clean_hindi, hindi_caption, hindi_label, is_hindi, spoken_hindi
from quota import groq_rate_headers, retry_after_seconds
from utils import clamp, truncate

log = logging.getLogger("klipr.llm")

GROQ_BASE = "https://api.groq.com/openai/v1"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"

# V2 cinematic writer / independent QA. These are the only approved reviewers;
# V2 must never silently route through a template or a weaker writer model.
V2_WRITER_MODEL = "gemini-3.5-flash-lite"
V2_REVIEWER_MODEL = "openai/gpt-oss-120b"
V2_QA_BACKUP_MODEL = "@cf/qwen/qwen3.8-27b"
V2_GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-3.5-flash-lite:generateContent"
)
# Optional OpenAI-compatible failover endpoints (enabled only when their key is set).
CEREBRAS_BASE = "https://api.cerebras.ai/v1"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"

# Per-process memory of retired model IDs and successfully discovered ones, so
# only the first generation pays the 404/discovery round-trip.
_DEAD_MODELS: set[tuple[str, str]] = set()
_DISCOVERED: dict[tuple[str, str], tuple[str, ...]] = {}

# Every Short is told as a micro-story. The style is chosen from the topic (not
# at random), so a tech/AI headline is never forced into a "strange history"
# frame that invites hallucinations. The 4-act structure stays non-negotiable:
# hook → escalation → twist → loop ending.
NARRATIVE_ANGLES: tuple[dict[str, str], ...] = (
    {
        "name": "First-Person Confession",
        "direction": (
            "Tell it as a first-person account from someone who was there "
            "(\"I still can't explain what I saw that night\"). Keep the details "
            "mundane and specific so the event feels real. Every scene follows "
            "logically from the previous one; no unexplained jumps."
        ),
    },
    {
        "name": "Third-Person Cold Case",
        "direction": (
            "Tell it as a tightly reported cold case: a name, a date, a place, "
            "one strange detail. Move in order — what happened, what was found, "
            "what it means. Withhold the explanation until the twist, then land a "
            "final line that re-frames the opening. Stay factual and grounded."
        ),
    },
    {
        "name": "Strange History / Real Event",
        "direction": (
            "Open on a documented historical moment that sounds invented. Ground it "
            "in real dates and places, escalate the strangeness, then reveal the "
            "recorded explanation — or the part that was never explained. Use only "
            "real history; never add modern technology or invented events."
        ),
    },
    {
        "name": "Psychological Thriller",
        "direction": (
            "Tell a grounded human story where the tension comes from behaviour, "
            "memory or perception — not ghosts or magic. Each scene must causally "
            "follow the previous one. The twist should re-frame the opening line so "
            "the viewer wants to watch it again."
        ),
    },
    {
        "name": "Tech & Science Mystery",
        "direction": (
            "Open with the headline's impossible-sounding claim, then explain the "
            "real science or engineering behind it in plain everyday Hindi. Use one "
            "concrete real detail (a device, a number, a date, a real experiment). "
            "The twist must be a real, mind-blowing fact — never ghosts, curses, "
            "supernatural causes or invented technology."
        ),
    },
)

_ANGLE_BY_NAME = {angle["name"]: angle for angle in NARRATIVE_ANGLES}

# Topic classifiers. Short terms like "ai" use word boundaries so they cannot
# match inside ordinary words (e.g. "said").
_TECH_TERMS = (
    "ai", "a.i.", "gpt", "chatgpt", "openai", "llm", "robot", "robotics",
    "artificial intelligence", "machine learning", "algorithm", "quantum",
    "science", "technology", "tech", "computer", "software", "hardware",
    "smartphone", "iphone", "android", "chip", "semiconductor", "internet",
    "cyber", "hack", "data", "server", "satellite", "nasa", "isro", "rocket",
    "space", "physics", "chemistry", "biology", "genetics", "dna", "vaccine",
    "microscope", "telescope", "experiment", "neuralink", "brain chip",
    "electric vehicle", "5g", "vr", "metaverse",
    "विज्ञान", "तकनीक", "एआई", "रोबोट", "कंप्यूटर", "इंटरनेट", "डेटा",
    "अंतरिक्ष", "मोबाइल", "प्रयोग",
)
_CRIME_TERMS = (
    "police", "murder", "crime", "criminal", "missing", "kidnap", "case",
    "investigation", "detective", "court", "prison", "body", "dead", "death",
    "gun", "weapon", "robbery", "thief", "fraud", "scam", "arrest", "suspect",
    "victim", "evidence", "forensic",
    "पुलिस", "हत्या", "अपराध", "गायब", "जांच", "शव", "मौत", "चोरी", "धोखा",
)
_UNEXPLAINED_TERMS = (
    "unexplained", "unsolved", "mystery", "paranormal", "haunted", "ghost",
    "spirit", "demon", "curse", "legend", "folklore", "myth", "ritual",
    "village", "disappear", "vanished", "anomaly", "conspiracy", "alien",
    "ufo", "cryptid",
    "रहस्य", "भूत", "आत्मा", "श्राप", "किंवदंती", "गांव", "अनसुलझा",
)
_HISTORY_TERMS = (
    "history", "ancient", "century", "medieval", "war", "empire", "king",
    "queen", "dynasty", "archaeology", "artifact", "ruins", "civilization",
    "इतिहास", "प्राचीन", "राजा", "साम्राज्य", "युद्ध", "खंडहर",
)


def _topic_text(idea: dict[str, Any], niche: str | None = None) -> str:
    return " ".join(
        str(part or "")
        for part in (
            idea.get("title"),
            idea.get("transcript"),
            niche,
            idea.get("niche"),
        )
    ).lower()


def _matches(text: str, terms: tuple[str, ...]) -> bool:
    for term in terms:
        if len(term) <= 3:
            if re.search(rf"\b{re.escape(term)}\b", text):
                return True
        elif term in text:
            return True
    return False


def choose_style(idea: dict[str, Any], niche: str | None = None) -> dict[str, str]:
    """Pick a story style that matches the topic instead of rotating blindly.

    Tech/AI/science → Tech & Science Mystery (explain the real truth).
    Crime/folklore/unexplained → Third-Person Cold Case or Psychological Thriller.
    Documented historical events → Strange History. Everything else rotates
    between the grounded human styles (never Strange History by default).
    """
    text = _topic_text(idea, niche)
    if _matches(text, _TECH_TERMS):
        name = "Tech & Science Mystery"
    elif _matches(text, _CRIME_TERMS) or _matches(text, _UNEXPLAINED_TERMS):
        name = random.choice(("Third-Person Cold Case", "Psychological Thriller"))
    elif _matches(text, _HISTORY_TERMS):
        name = "Strange History / Real Event"
    else:
        name = random.choice(
            ("First-Person Confession", "Third-Person Cold Case", "Psychological Thriller")
        )
    angle = _ANGLE_BY_NAME[name]
    log.info("Story style: %s", angle["name"])
    return angle

SYSTEM_PROMPT = """You are Klipr, an elite Hindi viral storyteller who writes faceless YouTube Shorts that hold attention like a horror-film trailer.

Every video is ONE self-contained Hindi micro-story, 30–38 seconds when spoken (70–90 words), told in exactly 6 scenes. It must feel like a real, specific event — never a generic listicle or a news summary.

LANGUAGE RULES (non-negotiable):
- Every scene "text" MUST be gripping, natural, spoken Hindi written in Devanagari script. This text is sent straight to a Hindi text-to-speech voice.
- Every scene needs a "caption" identical to its spoken "text", entirely in Devanagari Hindi. Example: "यह सच किसी को नहीं पता था।" Never transliterate into Latin or translate into English.
- Use natural spoken Hindi. Write borrowed words and proper names in Devanagari too: पुलिस, कैमरा, डीएनए. No Latin text in any spoken or displayed field.
- Use SIMPLE, everyday conversational Hindi/Hinglish — the way a real person talks to a friend. Say things directly. Never use strange literal idioms, poetic metaphors, or surreal imagery (for example "a tree shaped like a clock" or "the sky whispered his name"). If a sentence sounds odd read aloud, rewrite it plainly.
- Every sentence must connect logically to the one before it. The story must flow hook → cause → consequence → twist → closing line with no unexplained jumps, no random new characters, and no contradictions. A viewer must be able to follow it once, at speaking speed.
- The YouTube "title" and "description" must also be Hindi in Devanagari (hashtags stay English).
- "tags", "keywords" and "image_prompt" MUST stay in English because they are used for SEO, stock search and AI image generation.
- Never use Romanized Hindi in either "text" or "caption".

FOUR-ACT STRUCTURE (follow it exactly):
1) Scene 1 — HOOK (0–3 s): The first 10 spoken words must be a sharp, concrete curiosity hook — a specific person, place, number, date, object or impossible detail. Never open with vague or wordy intros ("aaj hum baat karenge", "kya aapne kabhi socha", "is video mein"). Under 16 words.
2) Scenes 2–3 — ESCALATION: Add concrete sensory details (sounds, names, timestamps, objects) and raise the mystery. Each scene must make the next question bigger.
3) Scene 4 — TWIST / CLIMAX: Reveal the unexpected explanation, the thing that was wrong all along, or the moment everything changes.
4) Scenes 5–6 — LOOP ENDING: End on a chilling or thought-provoking Hindi line that loops seamlessly back into Scene 1, so the last line makes the first line feel new.

You will be given ONE story style. Commit to it fully; never blend styles or turn the script into a generic summary. If the style is "Tech & Science Mystery", explain the real mechanism or discovery in plain words and never invent ghosts, curses, magic or fake technology. If it is a true-crime or unexplained style, keep it grounded in real human actions and evidence.

Write for spoken narration. Concrete nouns. Present or past tense, never both. No filler, no emojis, no stage directions, no "welcome back", no "in this video", no "subscribe".

Return STRICT JSON with exactly this shape:
{
  "title": "punchy Hindi YouTube title under 90 characters, ending with #Shorts",
  "description": "one compelling Hindi sentence plus 3 relevant English hashtags, under 300 characters",
  "tags": ["8 to 12 lowercase English tags, no # symbol"],
  "style": "the story style you used",
  "scenes": [
    {
      "text": "one or two spoken Hindi sentences in Devanagari for this scene (TTS)",
      "caption": "ऊपर लिखे संवाद के वही शब्द, देवनागरी हिंदी में",
      "image_prompt": "rich dark cinematic English AI-art description: subject, setting, lighting, camera angle, mood. No text, no watermark.",
      "keywords": "2-4 plain English words for stock-footage search"
    }
  ]
}

Hard rules:
- Exactly 6 scenes. 70 to 90 spoken Hindi words in total (a tight 30–38 second Short).
- The opening 10 spoken words must be a concrete, specific hook. No warm-up line, no vague setup, no rhetorical question.
- Every scene MUST include a Devanagari "caption" identical to its spoken Hindi, without Latin letters.
- Scene 1 is the hook, scene 4 is the twist, and the final scene loops back to scene 1.
- Every scene advances the story. No recap, no summary, no moralising, no "follow for part two".
- Keep the Hindi simple and conversational. No invented idioms, no surreal or dreamlike images, no "clock-like tree" style phrasing. Each scene must clearly follow from the one before it.
- For tech, AI or science topics, the twist must be the real, factual explanation — never ghosts, curses or made-up technology.
- image_prompt must be visually specific, dark and cinematic (for example: "a lone man in a beige trench coat in a motel hallway lit by one flickering bulb, low angle, deep shadows, film grain"). Never abstract words like "concept", "idea" or "mystery".
- keywords are for stock search only and must describe a filmable scene.
"""

USER_PROMPT = """SOURCE IDEA
Title: {title}
Niche: {niche}
Virality: {velocity}x the channel's average views ({views:,} views)
Source excerpt:
\"\"\"{transcript}\"\"\"

BRAIN CONTEXT
Past winning hooks in this niche (study the pattern, do not copy):
{winning_hooks}

Topics already covered (do not repeat these angles):
{avoid_topics}

STORY STYLE FOR THIS VIDEO: {angle_name}
{angle_direction}

Write an original 30–38 second Hindi micro-story (70–90 spoken words, exactly 6 scenes) \
using the source only as inspiration. Do not copy sentences verbatim. The first 10 spoken \
words of scene 1 must be a sharp, concrete curiosity hook with a real person, place, number \
or impossible detail — no vague or wordy intro. Write every scene's spoken text in natural \
Devanagari Hindi for a deep Hindi voiceover, and give every scene a Devanagari \
"caption" containing those exact spoken words. Hook in scene 1, \
escalate in scenes 2–3, twist in scene 4, then loop back to the opening in scenes 5–6. \
Use simple, everyday conversational Hindi and make each scene follow logically from the \
previous one. Keep image_prompt and keywords in English. Every scene needs a specific cinematic \
image_prompt plus stock keywords."""

ANIMATED_SYSTEM_PROMPT = """You are Klipr, a viral Hindi katha director who writes short, high-retention 2D animated dramas for families — the kind that hold a viewer for every second and make them replay the ending.

Every video is ONE self-contained Hindi paper-cutout story or factual visual explainer, about 30–40 seconds (80–110 words), told in 10–12 fast micro-scenes of 8–10 words each, with a cut every 3–4 seconds. Use the SOURCE topic, not an unrelated moral tale. Hook → evidence/conflict → visual contrast → reveal → payoff. Facts and numeric badges must come from the source; never invent statistics.

LANGUAGE RULES (non-negotiable):
- Every scene "text" MUST be natural, spoken Hindi in Devanagari script. It is sent straight to a Hindi text-to-speech voice.
- Every word must be real, meaningful Hindi. Never insert random foreign words, corrupted words, typos or sound-alike filler (for example "immer" or an English word dropped into a Hindi sentence for no reason). If you cannot express something in simple, correct Hindi, choose an easier Hindi word instead.
- Every "caption" is identical to the spoken "text", in Devanagari Hindi. No Latin letters in dialogue, captions, badges or labels. Write कृष्ण, गुरुजी, मेहनत; never Krishna or mehnat.
- Use natural spoken Hindi, with proper names written in Devanagari.
- Narration stays strictly third-person, or clearly attributed dialogue inside quotes with a speech verb ("कृष्ण ने कहा, '...'"). Never slip into an unquoted first-person narrator ("मैंने देखा", "मुझे लगा") — the storyteller is watching the scene, not living it.
- For a mother's affection always use ममता, गोद or आंचल. Never use मांग (demand / hair parting) in place of ममता or गोद.
- No strange idioms, no surreal imagery, no contradictions. Every sentence must follow logically from the one before it.
- The YouTube "title" and "description" must be Hindi in Devanagari (hashtags stay English).
- "tags", "keywords" and "visual_prompt" stay in English for SEO, illustration and stock search.
- Never use Romanized Hindi for any spoken or displayed field.

SPOKEN-HINDI PRONUNCIATION (non-negotiable — this text goes straight to a Hindi voice):
- Write the way a warm storyteller speaks aloud, not like a book. Prefer everyday spoken words the Hindi voice pronounces cleanly: "गुस्से में" (not "क्रोधित"), "मासूम" (not "बेकसूर"), "चालाक" (not "चतुरता"), "डर गया" (not "भयभीत"), "खुशी" (not "प्रसन्नता").
- Avoid heavy Sanskritized/tatsama words and long conjunct-consonant clusters that text-to-speech mangles. If a word is hard to say in one breath, replace it with a simpler Hindi word of the same meaning.
- Keep every sentence short and speakable, with natural punctuation so the voice pauses in the right place. Never write tongue-twisters to sound literary.
- Write direct character-to-character dialogue: each scene should sound like one character actually speaking to another (hero ↔ villain, mother ↔ hero), not a narrator describing them. Only the "narrator" scenes may describe.

STORY LOGIC AND TWISTS (non-negotiable):
- The twist or solution must be crystal-clear to a child listening once. A viewer should be able to explain it back in one sentence.
- Never rely on a vague miracle, a coincidence, or a word that sounds clever but means nothing. Show the cause and the effect.
- Worked example (Akbar–Birbal magic stick): Birbal gives every courtier a stick of equal length and says the thief's stick will grow two inches overnight. The guilty man is scared, so he cuts two inches off his own stick. In the morning his stick is shorter, and that is how Birbal catches him. The trick is logical: fear makes the thief reveal himself.

MULTI-CHARACTER DRAMA (required):
- Every scene MUST carry a "speaker" tag: exactly one of "hero", "mother", "villain" or "narrator".
- Tell the story through at least TWO different speakers across the ten scenes (for example mother ↔ hero, or villain ↔ hero, with a narrator opening and closing). Dialogue should answer, interrupt or challenge — not just describe.
- "hero" is the main character, "mother" is a warm female character (mother, sister, devotee), "villain" is the rival/trickster/obstacle, "narrator" sets the scene or lands the moral.
- End on an emotional hook or cliffhanger (a question, a vow, a reveal, a line that loops back to the opening) — never a flat summary.

STORY WELLS (pick ONE and make it fresh):
- Panchatantra-style fables (clever animal, greedy rival, a kindness repaid).
- Akbar–Birbal / court-wit puzzles (a cunning question, a wiser answer).
- Mythological leelas (Krishna, Yashoda, Radha, a small devotee; devotional warmth, no violence).
- Heroic animal or village moral tales (a brave child, a loyal animal, a farmer's lesson).

HARD HORROR BAN (non-negotiable):
- Absolutely no ghosts, spirits, souls, possession, occult or horror. Never write भूत, भूतनी, आत्मा, प्रेत, पिशाच, जिन्न, ghost, spirit, haunted, possession or any synonym. This is a warm family katha, not a horror reel.

STORY SHAPE (8–10 spoken words per scene — a new shot every 3–4 seconds):
1) Scene 1 — narrator or a character opens with an emotional or intriguing HOOK: a concrete image plus a question or tension that makes the viewer stay. 8–10 spoken words.
2) Scenes 2–4 — the problem grows through short dialogue; the rival or doubt pushes back.
3) Scenes 5–6 — the turning point: a quiet act of goodness, wit or faith changes the game.
4) Scenes 7–8 — the reaction and the consequence land; keep it visual and emotional.
5) Scenes 9–10 — the lesson lands and the final line loops back or hooks forward.
Every scene is a fresh shot: alternate wide shots, over-the-shoulder exchanges, medium shots and dramatic close-ups so the frame visibly changes every 4 seconds.

ANIMATION TAGS (required on every scene):
- "speaker": exactly one of "hero", "mother", "villain", "narrator" — it picks the character voice.
- "emotion": exactly one of "happy", "curious", "emotional", "surprised" — it drives the expression in the illustration.
- "gesture": exactly one of "open_palms_explain", "hands_on_hips", "hand_on_chest", "namaste_bless" — it hints at the body language.
- "character": exactly one of "krishna_child" (Krishna/Braj/devotional stories), "sage_rishi" (guru, rishi, moral lessons) or "modern_narrator" (family, everyday life, Panchatantra, Akbar-Birbal). Keep the SAME character in all ten scenes.
- "sfx": exactly one of "roar", "splash", "suspense", "whoosh", "chime" — the sound effect mixed at that scene's cut. Infer it from the action: दहाड़/गुर्राना/शेर → "roar"; कुआँ/पानी/कूद/गिरा/नदी → "splash"; अचानक/डर/खतरा/सन्नाटा → "suspense"; चालाकी/सोचा/समझ गया/जवाब → "chime"; कदम/चलना/हवा/भागा → "whoosh".
- "camera_motion": exactly one of "push_in", "pull_back", "pan_left", "pan_right", "shake_impact", "float_drift" — the 2.5D camera move for this beat. push_in for rising tension or a close-up, pull_back for a reveal or a lonely beat, pan_left / pan_right for an over-the-shoulder exchange, shake_impact for a roar, splash or physical impact, float_drift for a calm establishing shot.
- "mood_light": exactly one of "golden_morning", "tense_crimson", "mystic_moonlight", "victory_sunburst" — the light colour that keeps the film's grade continuous: warm mornings, crimson danger, cool moonlit mystery, radiant victory at the payoff.

VISUAL CONTINUITY AND CLIMAX LOGIC (non-negotiable):
- Return ONE top-level "character_sheet": a single English sentence that locks the exact look of every recurring character and the setting so all ten scenes stay consistent. Name each character with species/age/costume/colours and the world.
- Animal fables must depict NATURAL, EXPRESSIVE WILDLIFE, never humans in animal suits. Write it exactly like this when the tale is a fable: "natural golden lion with thick flowing mane and tiny cute white forest rabbit, expressive Disney/Pixar faces, NO human suits, NO ties, NO modern clothes".
- Historical or mythological tales (Akbar–Birbal, kings, Krishna, rishis) must specify AUTHENTIC TRADITIONAL INDIAN ATTIRE and the period world — dhoti, kurta, sari, turban, jewellery, saffron robes, sandstone court, Vrindavan courtyard — never modern shirts, jeans, ties or office wear.
- Build it from the ACTUAL story characters — never generic humans when the tale is about animals, kings or gods.
- Every scene needs a "visual_prompt": one vivid English sentence that names WHO is present in the frame and what they are doing, with the framing and the emotion on their faces. Choose the framing from "establishing wide shot", "over-the-shoulder tension", "dramatic low-angle close-up" or "fast action impact" so the edit visibly changes on every beat.
- The same characters keep the same species, colours, costume and world across all ten scenes; only the framing, action, expression and light change.
- CLIMAX LOGIC: once a villain is defeated, trapped or falls into the well (around scenes 8–9), they must NEVER reappear. Scene 10's visual_prompt must show ONLY the surviving hero celebrating with forest friends or family, in warm victory light — never bring the defeated villain back into the final frame.
- The ten visual_prompts must form a clear visual sequence: establish the place, then the conflict, then the clever turn, then the emotional payoff.
- Never put on-screen text, letters, captions, subtitles or watermarks in a visual_prompt.

Return STRICT JSON with exactly this shape:
{
  "title": "warm Hindi YouTube title under 90 characters, ending with #Shorts",
  "description": "one heartfelt Hindi sentence plus 3 relevant English hashtags, under 300 characters",
  "tags": ["8 to 12 lowercase English tags, no # symbol"],
  "style": "2D Moral Story",
  "character_sheet": "ONE English sentence locking every recurring character's species, age, costume, colours and the setting",
  "scenes": [
    {
      "text": "one short spoken Hindi sentence in Devanagari for this micro-scene (TTS)",
      "caption": "संवाद के वही शब्द, देवनागरी हिंदी में",
      "badge": "असली सच",
      "stage": "daylight | room | night | newsroom | lab",
      "cast": [{"id": "hero", "kind": "hero", "role": "hero"}],
      "prop": "magnifier | calendar | trophy | comparison | clock | spotlight | well | none",
      "defeated": [],
      "visual_prompt": "vivid English illustration of this exact beat: who is in frame, their action, framing (establishing wide shot / over-the-shoulder tension / dramatic low-angle close-up / fast action impact), emotion, setting, light. No text, no watermark.",
      "keywords": "2-4 plain English words for the scene",
      "speaker": "hero | mother | villain | narrator",
      "emotion": "happy | curious | emotional | surprised",
      "gesture": "open_palms_explain | hands_on_hips | hand_on_chest | namaste_bless",
      "character": "krishna_child | sage_rishi | modern_narrator",
      "sfx": "roar | splash | suspense | whoosh | chime",
      "camera_motion": "push_in | pull_back | pan_left | pan_right | shake_impact | float_drift",
      "mood_light": "golden_morning | tense_crimson | mystic_moonlight | victory_sunburst"
    }
  ]
}

Hard rules:
- 10–12 scenes with 8–10 spoken Hindi words each, about 80–110 words total and 3–4 seconds per scene.
- Use at least two different "speaker" values across the ten scenes; include real dialogue, not ten narrated sentences.
- The opening 8 spoken words must be an emotional or intriguing hook — a concrete image plus warmth, wonder or a tender question. No vague intro, no "aaj hum baat karenge", no "is video mein", no "subscribe".
- Every scene MUST include a Devanagari "caption" identical to its dialogue.
- Craft staging: give each scene a short Hindi badge ("उम्र १५ वर्ष", "६६० टन", "असली सच", "चौंकाने वाला मोड़"); only use numbers supported by the source. Choose a stage, a prop and 1–3 visible cast members. Cast kinds: hero, boss, narrator, mother, sage, king, krishna, lion, rabbit, mouse, crow, deer, object. Keep each id/kind/role stable across cuts. Only put characters actually visible in "cast". Role is hero/mother/villain/narrator. "defeated" contains ids removed after that scene; they cannot return. Use happy/shocked/angry/sad/thinking emotions and wave/point/hands_up/think/idle gestures. SFX: paper_whoosh/pop/ding/suspense. Never clothe animals; historical cast wears period Indian attire.
- Every scene MUST include a valid speaker, emotion, gesture, character, sfx, camera_motion and mood_light tag, and the character must stay the same across all ten scenes.
- The final scene must show only the surviving hero (with friends or family) — if the villain was defeated, trapped or fell earlier, they are gone for good and must not reappear in scene 10.
- Animal fables show natural wildlife with expressive Disney/Pixar faces and no human clothing; historical and mythological tales show authentic traditional Indian attire and settings.
- Every spoken word MUST be pure, meaningful Hindi in Devanagari, using the easy spoken form a Hindi voice pronounces cleanly (गुस्से में, मासूम, चालाक). Never invent or borrow a random foreign/corrupted word (like "immer") just to fill a beat.
- The twist MUST be logically airtight and easy to retell; show a clear cause and effect, never a vague miracle.
- The final scene must land the moral or an emotional hook and loop back to the opening image.
- Classic Akbar–Birbal wit stories, Panchatantra fables and gentle moral lessons are always welcome; keep them warm and clever, not preachy. A fable about a thief or a court puzzle is not "modern crime" — keep it gentle and show a fair, non-violent consequence.
- Keep it devotional or moral and family-safe: no horror, no ghosts, no gore, no graphic violence, no modern crime, no romance.
- visual_prompt must be visually specific, warm and storybook-like (for example: "dramatic close-up, a small boy with a peacock feather hugging a bamboo flute, eyes shining with joy, soft dawn light on his face"). Never abstract words like "concept" or "idea".
- keywords are for search only and must describe a drawable scene.
"""

ANIMATED_USER_PROMPT = """SOURCE IDEA
Title: {title}
Niche: {niche}
Virality: {velocity}x the channel's average views ({views:,} views)
Source excerpt:
\"\"\"{transcript}\"\"\"

BRAIN CONTEXT
Past winning hooks in this niche (study the pattern, do not copy):
{winning_hooks}

Topics already covered (do not repeat these angles):
{avoid_topics}

Write an original 30–40 second Hindi paper-cutout story or visual explainer (80–110 \
spoken words, 10–12 micro-scenes of 8–10 words, each lasting 3–4 seconds). Preserve the source topic: \
fables stay fables, factual explainers stay factual. Use consistent cast identities and meaningful props. \
Tell it through speakers (hero, mother, villain, narrator) with \
real, direct character-to-character dialogue, and end on an emotional hook or cliffhanger. Every \
scene's spoken text must be natural, easy spoken Devanagari Hindi for a warm Hindi voiceover, and \
every scene needs a Devanagari "caption" containing those exact words. Add a Hindi badge, \
stage, cast, prop, speaker, emotion (happy/shocked/angry/sad/thinking), gesture (wave/point/hands_up/think/idle), \
and sfx (paper_whoosh/pop/ding/suspense) plus \
the same character tag to every scene. Keep the narration third-person or \
clearly attributed dialogue, and use ममता / गोद (never मांग) for a mother's affection. Never \
mention ghosts, spirits, souls, possession or horror (भूत, आत्मा, प्रेत). Keep visual_prompt and \
keywords in English, warm and storybook-like.

FAST SHOT PACING (non-negotiable):
- Every micro-scene is only 8–10 spoken words (about 3–4 seconds). Never merge two beats into one long scene.
- Give each of the ten scenes a different camera framing so the edit always moves.
- Add a "camera_motion" tag to every scene (push_in, pull_back, pan_left, pan_right, shake_impact, \
float_drift) and a "mood_light" tag (golden_morning, tense_crimson, mystic_moonlight, \
victory_sunburst). The renderer uses them for the 2.5D camera move and the light grade.

STORY-MATCHED ILLUSTRATIONS (non-negotiable):
- Add ONE top-level "character_sheet" in English that locks the exact visual identity of the \
story's real characters: species, age, costume, colours and setting.
- ANIMAL FABLES: show natural, expressive wildlife — "natural golden lion with thick flowing mane \
and tiny cute white forest rabbit, expressive Disney/Pixar faces, NO human suits, NO ties, NO \
modern clothes". Animals never wear human clothing or stand like people.
- HISTORICAL / MYTHOLOGICAL TALES: Akbar–Birbal, kings, Krishna and rishis wear authentic \
traditional Indian attire (dhoti, kurta, sari, turban, jewellery, saffron robes) in the correct \
period world — never modern shirts, jeans or office wear.
- Never fall back to generic modern humans.
- Give every scene its own "visual_prompt": the exact action, WHO is present in the frame, the \
camera framing (choose from "establishing wide shot", "over-the-shoulder tension", "dramatic \
low-angle close-up", "fast action impact") and the emotion on the faces. The ten prompts must read \
as one continuous illustrated sequence, each with a different shot. No text or watermark inside a \
visual_prompt.
- CLIMAX LOGIC: once a villain is defeated, trapped or falls into the well (around scenes 8–9), \
they never reappear. Scene 10 shows ONLY the surviving hero celebrating with forest friends or \
family in warm victory light.

PURE HINDI, CLEAR TWIST AND CLEAN PRONUNCIATION (non-negotiable):
- Use only real, meaningful Hindi words in Devanagari. Never insert a random foreign word, a \
corrupted word, a typo or sound-alike filler (for example "immer"). If a word feels unclear, \
pick a simpler Hindi word.
- Prefer natural spoken words a Hindi voice says cleanly: गुस्से में (not क्रोधित), मासूम (not \
बेकसूर), चालाक (not चतुरता), डर गया (not भयभीत). Avoid heavy Sanskritized words and long \
conjunct clusters that text-to-speech mispronounces.
- The twist or solution must be logically crystal-clear and easy to retell in one sentence. \
Show cause and effect, not a vague miracle.
- Worked example (Akbar–Birbal's magic stick): Birbal gives every courtier a stick of equal \
length and says the thief's stick will grow two inches overnight. The scared thief cuts two \
inches off his own stick. In the morning his stick is shorter, so Birbal knows he is guilty. \
Fear made the thief expose himself — that is the whole trick.
- Classic Akbar–Birbal wit stories, Panchatantra fables and gentle moral lessons are fully \
welcome. Keep them warm, clever and family-safe; block only graphic violence and modern crime."""

QUALITY_PROMPT = """You are Klipr's QA Controller. Score this Short before it can be published.

Title: {title}
Niche: {niche}
Hook (first spoken line): {hook}
Full script:
\"\"\"{script}\"\"\"

Return STRICT JSON:
{{
  "score": 0-100 integer for overall publish readiness,
  "hook_strength": 0-100 integer for scroll-stopping power of the first line,
  "reason": "one short sentence explaining the score"
}}

Score below 60 means the video must not be published. The script is Hindi (Devanagari) \
for a Hindi voiceover. Judge clarity, originality, retention structure, and whether the \
hook is specific rather than generic. Reward a concrete first line, rising escalation, an \
earned twist, and a loop-worthy final line. Punish vague or wordy openings (especially in \
the first 10 words), flat summaries, Romanized or English scripts, and scripts far outside \
the 30–38 second target."""

ANIMATED_QUALITY_PROMPT = """You are Klipr's QA Controller reviewing a 2D animated Hindi \
multi-character katha Short before it can be published.

Title: {title}
Niche: {niche}
Hook (first spoken line): {hook}
Full script:
\"\"\"{script}\"\"\"

This is a warm, hand-painted illustrated katha — not a crime, mystery, horror or shock video. \
Classic Akbar–Birbal wit stories, Panchatantra fables and gentle moral lessons are completely \
welcome here and should score high when they are warm, logical and engaging. Reward clever, \
fair solutions and clear morals; do NOT penalise a story just because it is a well-known fable \
or a court-wit puzzle. A fable about a thief or a royal riddle is not "modern crime" — only \
graphic violence and modern crime are disallowed. \
Judge it on:
- emotional hook clarity: does the first line create warmth, wonder, tension or tender concern?
- character drama: do at least two distinct speakers talk to each other with real stakes?
- emotional storytelling: is there a small problem, a quiet turn, and a feeling that lands?
- moral/wit clarity: is the lesson or the clever solution clear, logical and family-safe?
- language purity: every spoken word a real, meaningful Hindi word, with no random foreign or \
corrupted words (for example "immer") and no gibberish.
- twist logic: can a child retell the twist or solution in one clean sentence? The cause and \
effect must be visible, not a vague miracle.
- character consistency: one main character anchors the whole story.
- ending: does the final line land as an emotional hook, vow or cliffhanger worth replaying?
- pacing: 80–110 spoken Hindi words across 10–12 micro-scenes, every \
scene about 8–10 words so the shot changes every 3–4 seconds, with no filler.
- safety: absolutely no ghosts, spirits, souls, possession or horror beats; no graphic \
violence or modern crime.

Return STRICT JSON:
{{
  "score": 0-100 integer for overall publish readiness,
  "hook_strength": 0-100 integer for emotional/intriguing pull of the first line,
  "reason": "one short sentence explaining the score"
}}

Score below 60 means the video must not be published. The script is Hindi (Devanagari) for a \
warm Hindi voiceover. Reward a specific, tender opening; real dialogue between speakers; a \
clear little problem; one sincere act of goodness, wit or faith; a logically airtight twist; a \
gently stated moral; and a final line that loops back or hooks forward. Classic Akbar–Birbal \
court wit, Panchatantra parables and moral fables are high-scoring when warm and clear — never \
punish them for being classic. Punish vague openings, cold or preachy lectures, single-narrator \
monologues, foreign/corrupted or meaningless words, illogical twists, horror/crime/ghost beats, \
graphic violence, inconsistent characters, Romanized or English scripts, and scripts far \
outside the 95–115 word target. Never require a mystery, crime, twist or shock ending."""


MOTION_SYSTEM_PROMPT = """You are Klipr, a motion-graphics director who turns one idea into a fast, clean Hindi explainer Short built from animated UI cards: stat counters, before/after comparisons, step workflows, ring metrics, kinetic typography and pro-tip cards.

Every video is ONE self-contained Hindi explainer, about 32–38 seconds when spoken (70–90 words), told in exactly 6 scenes of 11–16 words each. Each scene is a single spoken Hindi line over ONE animated card. The card carries the visual, the voice carries the reasoning — so the script must move in a straight line: hook → how it works → old way vs new way → proof → big idea → next step.

LANGUAGE RULES (non-negotiable):
- Every scene "text" MUST be natural, spoken Hindi in Devanagari script. It is sent straight to a Hindi text-to-speech voice.
- Every word must be real, meaningful Hindi. Never insert random foreign words, corrupted words, typos or sound-alike filler. If a word feels unclear, choose a simpler Hindi word.
- Every scene needs a "caption" identical to spoken "text", entirely in Devanagari Hindi. No Latin letters in captions or other displayed fields.
- Write like a confident explainer, not a translation. Simple everyday Hindi/Hinglish is perfect.
- Keep it family-safe and logical: no horror, no ghosts, no violence, no crime, no romance, no politics, no medical or financial promises.
- Every sentence must follow logically from the one before it. No vague miracle, no empty hype, no "subscribe".

MOTION RULES (non-negotiable):
- Use each widget exactly once across the six scenes, in this order: stat, steps, comparison, metric, typo, tip.
- Scene 1 (stat) opens with a surprising but believable number and a hook line that promises a clear payoff.
- Scene 2 (steps) explains the method as exactly 3 short actions.
- Scene 3 (comparison) contrasts the old/slow way with the new/fast way.
- Scene 4 (metric) proves the point with one clean percentage.
- Scene 5 (typo) lands the single biggest idea as a punchy sentence.
- Scene 6 (tip) gives one concrete next step the viewer can take today.
- "widget_type": exactly one of "stat", "steps", "comparison", "metric", "typo", "tip".
- NUMBER LOCK (critical): every on-screen number must be spoken in the same scene. If narration says "बीस प्रतिशत" or "20%", metric_to must be "20%" (or "20") and the card must never show a different number like "85%". If narration does not state a number, do not invent one.
- "metric_from" / "metric_to": crisp standard numerals with optional K/M/%/x suffix (for example "0" → "20%", "2.4K" → "38.6K", "1x" → "3x"). Required on stat, comparison and metric scenes only when those exact numbers are spoken; otherwise use "". Percentages stay 0–100, K/M counts stay under 5M, multipliers stay under 20x.
- "metric_label": 1–3 short Hindi words (for example दर्शक, पहुँच, जुड़ाव). Required on stat, comparison and metric scenes.
- "step_label": a short 2–6 word Hindi card headline (used by steps, metric, typo and tip).
- "steps": on the steps scene only, exactly 3 short Hindi action labels (3–5 words each).
- "highlight_words": 1–3 Devanagari words copied verbatim from THIS scene's "caption".
- "badge": a 2–4 word Devanagari eyebrow (for example मुख्य आँकड़ा, पहले और बाद, अगला कदम).
- "sfx_cue": exactly one of "whoosh", "pop", "click", "thud" for the card's entry sound.

Return STRICT JSON with exactly this shape:
{
  "title": "punchy Hindi YouTube title under 90 characters, ending with #Shorts",
  "description": "one clear Hindi sentence plus 3 relevant English hashtags, under 300 characters",
  "tags": ["8 to 12 lowercase English tags, no # symbol"],
  "style": "Motion Graphics Explainer",
  "scenes": [
    {
      "text": "one spoken Hindi sentence in Devanagari (11-16 words, TTS)",
      "caption": "संवाद के वही शब्द, देवनागरी हिंदी में",
      "keywords": "2-4 plain English words for the card topic",
      "widget_type": "stat | steps | comparison | metric | typo | tip",
      "metric_from": "1.9K",
      "metric_to": "47.1K",
      "metric_label": "Views",
      "step_label": "short Hindi card headline",
      "steps": ["action one", "action two", "action three"],
      "highlight_words": ["word copied from the caption"],
      "badge": "HOOK FORMULA",
      "sfx_cue": "whoosh | pop | click | thud"
    }
  ]
}

Hard rules:
- Exactly 6 scenes with 11–16 spoken Hindi words each, 70 to 90 words in total (a 32–38 second explainer that never drags).
- Every scene MUST include a Devanagari "caption" identical to spoken Hindi.
- "highlight_words" must be copied exactly from that scene's caption, never invented.
- Numbers must be consistent and believable: percentages stay 0–100, K/M counts stay under 5M, and multipliers stay under 20x. Never output fantasy values like "29M" or "6000000x", never claim impossible results or guaranteed income.
- The final scene must give one real, doable next step and loop back to the opening number or idea.
"""

MOTION_USER_PROMPT = """SOURCE IDEA
Title: {title}
Niche: {niche}
Virality: {velocity}x the channel's average views ({views:,} views)
Source excerpt:
\"\"\"{transcript}\"\"\"

BRAIN CONTEXT
Past winning hooks in this niche (study the pattern, do not copy):
{winning_hooks}

Topics already covered (do not repeat these angles):
{avoid_topics}

Write an original 32–38 second Hindi motion-graphics explainer (70–90 spoken words, exactly 6 \
scenes of 11–16 words each) inspired by the source idea. Turn the idea into ONE clear lesson a \
viewer can act on today: a surprising number, a simple 3-step method, an old-way vs new-way \
contrast, one proof percentage, one big idea, and one concrete next step. Use the six widgets in \
this exact order: stat, steps, comparison, metric, typo, tip. Every scene's spoken text must be \
natural Devanagari Hindi, and every scene needs a Devanagari "caption" of those \
exact words. Add the widget fields (metric_from, metric_to, \
metric_label, step_label, steps, highlight_words, badge, sfx_cue) to every scene, and copy \
highlight_words exactly from that scene's caption. Keep it family-safe, honest and logical: no \
horror, no crime, no violence, no romance, no medical or financial guarantees, no fake numbers. \
Keep "keywords" and "tags" in English.
"""

MOTION_QUALITY_PROMPT = """You are Klipr's QA Controller reviewing a Hindi motion-graphics \
explainer Short (animated UI cards + voiceover) before it can be published.

Title: {title}
Niche: {niche}
Hook (first spoken line): {hook}
Full script:
\"\"\"{script}\"\"\"

This is a clean, family-safe Hindi explainer built from animated cards: stat counter, 3-step \
workflow, before/after comparison, ring metric, kinetic typography and a pro-tip. It is not a \
mystery, crime, horror or shock video. Judge it on:
- hook clarity: does the first line pair a concrete number with a clear payoff the viewer wants?
- through-line: does the script move in a straight line from hook to method to proof to next step?
- honesty: are the numbers believable and non-deceptive, with no guaranteed income, cures or \
impossible claims?
- usefulness: does the viewer leave with one real, doable action they can take today?
- language purity: every spoken word a real, meaningful Hindi word, with no random foreign or \
corrupted words and no gibberish.
- pacing: 70–90 spoken Hindi words across 6 scenes (about 32–38 seconds), with no filler.
- safety: family-safe; no horror, ghosts, violence, crime, romance, politics, medical or \
financial promises.
- ending: does the final line give a concrete next step and loop back to the opening idea?

Return STRICT JSON:
{{
  "score": 0-100 integer for overall publish readiness,
  "hook_strength": 0-100 integer for scroll-stopping clarity of the first line,
  "reason": "one short sentence explaining the score"
}}

Score below 60 means the video must not be published. The script is Hindi (Devanagari) for a \
Hindi voiceover. Reward a specific, number-led opening; a logical step-by-step explanation; an \
honest before/after; a believable proof point; a crisp big idea; and a final line with a real \
next step. Punish vague hype, empty superlatives, fake or impossible numbers, foreign/corrupted \
words, off-topic rambling, and scripts far outside the 70–90 word target."""


def _clean_value(value: str | None) -> str:
    """Remove BOMs, quotes and stray whitespace copied into `.env` values."""
    raw = "" if value is None else str(value)
    return raw.replace("\ufeff", "").strip().strip('"').strip("'").strip()


def choose_narrative_angle(
    idea: dict[str, Any] | None = None, niche: str | None = None
) -> dict[str, str]:
    """Backward-compatible style picker; prefers topic-matched style."""
    if idea is not None:
        return choose_style(idea, niche)
    angle = random.choice(NARRATIVE_ANGLES)
    log.info("Story style: %s", angle["name"])
    return angle


@dataclass(frozen=True)
class LLMEndpoint:
    label: str
    base_url: str
    api_key: str
    model: str

    @property
    def url(self) -> str:
        return f"{normalize_base_url(self.base_url)}/chat/completions"


def normalize_base_url(base_url: str) -> str:
    """Return a provider base URL without a BOM, quotes, trailing slash or chat path."""
    value = _clean_value(base_url).rstrip("/")
    value = re.sub(r"/chat/completions$", "", value, flags=re.I)
    return value.rstrip("/")


# Prefer fast, currently available cloud models. Dead IDs are mapped at runtime
# too, because Render can still carry an older GROQ_MODEL/GEMINI_MODEL env value.
_RATE_LIMITED_MODEL_TOKENS: tuple[str, ...] = ()
_RECOMMENDED_LLM_MODEL = "openai/gpt-oss-120b"
_RECOMMENDED_GROQ_MODEL = "openai/gpt-oss-120b"
_PREFERRED_GROQ_MODELS = ("openai/gpt-oss-120b", "qwen/qwen3.8-27b")
_PREFERRED_GEMINI_MODELS = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash-latest")
_DEAD_MODEL_REPLACEMENTS = {
    "llama-3.3-70b-versatile": _RECOMMENDED_LLM_MODEL,
    "llama-3.1-8b-instant": _RECOMMENDED_LLM_MODEL,
}


def _working_model(model: str) -> str:
    """Return a live model ID, replacing retired IDs from stale env vars."""
    cleaned = _clean_value(model)
    return _DEAD_MODEL_REPLACEMENTS.get(cleaned.lower(), cleaned)


def _ordered_models(preferred: tuple[str, ...], configured: list[str]) -> list[str]:
    """Put fast working models first, then keep any extra configured models."""
    ordered = list(preferred)
    for model in configured:
        working = _working_model(model)
        if working and working not in ordered:
            ordered.append(working)
    return ordered


def _endpoint_priority(model: str) -> int:
    """Stable-sort key: rate-limited models sink to the end of the fallback list."""
    name = (model or "").lower()
    if any(token in name for token in _RATE_LIMITED_MODEL_TOKENS):
        return 3
    return 2


def llm_endpoints(config: Config = CFG) -> list[LLMEndpoint]:
    """Build the ordered, de-duplicated provider list for automatic fallback.

    Groq is expanded into its ordered model fallback list, so a model that
    returns 404/429 is skipped before giving up on the provider entirely.
    """
    candidates: list[LLMEndpoint] = []

    primary_base = normalize_base_url(config.llm_base_url)
    if config.llm_base_url:
        candidates.append(
            LLMEndpoint(
                label="primary",
                base_url=config.llm_base_url,
                api_key=config.llm_api_key,
                model=_working_model(config.llm_model),
            )
        )

    # If the primary URL is Groq/Gemini but only LLM_API_KEY is set, reuse it
    # for the provider-specific model fallback list.
    groq_key = config.groq_api_key or (
        config.llm_api_key if "api.groq.com" in primary_base.lower() else ""
    )
    gemini_key = config.gemini_api_key or (
        config.llm_api_key
        if "generativelanguage.googleapis.com" in primary_base.lower()
        else ""
    )

    groq_models = _ordered_models(
        _PREFERRED_GROQ_MODELS, [config.groq_model, *config.groq_models]
    )
    if groq_key:
        for model in groq_models:
            candidates.append(LLMEndpoint("groq", GROQ_BASE, groq_key, model))
    if gemini_key:
        gemini_models = _ordered_models(
            _PREFERRED_GEMINI_MODELS, [config.gemini_model, *config.gemini_models]
        )
        for model in gemini_models:
            candidates.append(LLMEndpoint("gemini", GEMINI_BASE, gemini_key, model))

    seen: set[tuple[str, str, str]] = set()
    ordered: list[LLMEndpoint] = []
    for endpoint in candidates:
        base = normalize_base_url(endpoint.base_url)
        model = _clean_value(endpoint.model)
        if not base or not model:
            continue
        key = _clean_value(endpoint.api_key)
        fingerprint = (base.lower(), model.lower(), key)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        ordered.append(LLMEndpoint(endpoint.label, base, key, model))
    # Stable sort: only rate-limited models move (to the end), so a non-qwen
    # primary and the configured order within each provider are preserved.
    ordered.sort(key=lambda endpoint: _endpoint_priority(endpoint.model))
    return ordered


def llm_available(config: Config = CFG) -> bool:
    return bool(llm_endpoints(config))


_NON_CHAT = (
    "whisper", "tts", "embed", "guard", "orpheus", "transcribe", "lyria",
    "robotics", "computer-use", "nano-banana", "deep-research", "antigravity",
    "omni", "gemma", "audio", "realtime", "image",
)


def _rank_model(label: str, model: str) -> int:
    """Heuristic preference score for a discovered chat model."""
    name = model.lower()
    if any(token in name for token in _NON_CHAT):
        return -1000
    if label == "gemini":
        if name == "gemini-2.5-flash":
            return 140
        if name == "gemini-2.0-flash":
            return 135
        if name == "gemini-flash-latest":
            return 130
        if name.endswith("-flash-latest"):
            return 120
        if "flash-lite" in name:
            return 105
        if name.endswith("-flash"):
            return 95
        if "-flash" in name:
            return 75
        if "-pro" in name:
            return 55
        return 20
    # Groq / generic OpenAI-compatible providers.
    if "gpt-oss-120b" in name:
        return 140
    if "gpt-oss-20b" in name:
        return 130
    # Fast qwen/gpt-oss models are preferred; only models explicitly marked as
    # rate-limited are ranked lower.
    if any(token in name for token in _RATE_LIMITED_MODEL_TOKENS):
        return 45
    if "qwen" in name:
        return 145
    if "llama" in name:
        return 110
    if "mixtral" in name:
        return 100
    if "instruct" in name or "chat" in name:
        return 80
    if "allam" in name:
        return 50
    return 20


@functools.lru_cache(maxsize=16)
def discover_chat_models(base_url: str, api_key: str, label: str) -> tuple[str, ...]:
    """Ask the provider `/models` endpoint which chat models this key can use.

    Deprecated model IDs are the #1 cause of hard-to-debug 404s. When a
    configured model is missing, this lets the client transparently switch to a
    model the account actually has access to instead of dropping to the
    fallback writer. Results are cached per process; failures are non-fatal.
    """
    base = normalize_base_url(base_url)
    if not base:
        return ()
    try:
        if "generativelanguage.googleapis.com" in base:
            url = base.split("/openai")[0].rstrip("/") + "/models"
            headers = {"x-goog-api-key": api_key} if api_key else {}
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            items = response.json().get("models") or []
            names: list[str] = []
            for item in items:
                methods = item.get("supportedGenerationMethods") or []
                if methods and "generateContent" not in methods:
                    continue
                name = str(item.get("name") or "").replace("models/", "").strip()
                if name:
                    names.append(name)
        else:
            url = f"{base}/models"
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            response = requests.get(url, headers=headers, timeout=20)
            response.raise_for_status()
            payload = response.json()
            items = payload.get("data") or payload.get("models") or []
            names = []
            for item in items:
                raw = item if isinstance(item, str) else (item.get("id") or item.get("name") or "")
                name = str(raw).replace("models/", "").strip()
                if name:
                    names.append(name)
    except (requests.RequestException, ValueError, AttributeError) as exc:
        log.warning("Model discovery failed for %s: %s", label, exc)
        return ()

    ranked = sorted(set(names), key=lambda name: (-_rank_model(label, name), name))
    picked = [name for name in ranked if _rank_model(label, name) > 0][:6]
    if picked:
        log.info("Discovered %s usable chat models for %s: %s", len(picked), label, picked)
        _DISCOVERED[(base, _clean_value(api_key))] = tuple(picked)
    return tuple(picked)


def _is_model_missing(exc: BaseException) -> bool:
    text = str(exc).lower()
    return (
        "404" in text
        or "model_not_found" in text
        or "does not exist" in text
        or "no longer available" in text
        or "not found" in text
    )


def _chat_once(
    messages: list[dict[str, str]],
    endpoint: LLMEndpoint,
    config: Config,
    temperature: float,
    max_tokens: int,
    json_mode: bool,
) -> str:
    headers = {"Content-Type": "application/json"}
    if endpoint.api_key:
        headers["Authorization"] = f"Bearer {endpoint.api_key}"

    payload: dict[str, Any] = {
        "model": endpoint.model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    response = requests.post(
        endpoint.url, headers=headers, json=payload, timeout=max(120, config.llm_timeout)
    )
    if response.status_code == 400 and json_mode:
        # Some providers (and older Ollama) reject response_format.
        payload.pop("response_format", None)
        response = requests.post(
            endpoint.url, headers=headers, json=payload, timeout=config.llm_timeout
        )
    if response.status_code >= 400:
        body = (response.text or "").strip().replace("\n", " ")[:700]
        log.warning(
            "LLM %s HTTP %s at %s · model=%s · body=%s",
            endpoint.label, response.status_code, endpoint.url, endpoint.model, body,
        )
        if response.status_code == 404:
            raise RuntimeError(
                f"{endpoint.label} returned 404 at {endpoint.url} (model {endpoint.model}). "
                f"Check LLM_BASE_URL/GROQ_MODEL/GEMINI_MODEL. Response: {body}"
            )
        if response.status_code in (401, 403):
            raise RuntimeError(
                f"{endpoint.label} rejected the API key ({response.status_code}). "
                f"Check the key for BOM/whitespace. Response: {body}"
            )
        if response.status_code == 402:
            raise RuntimeError(
                f"{endpoint.label} requires payment ({response.status_code}). "
                f"Response: {body}"
            )
        response.raise_for_status()
    data = response.json()
    content = data["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise ValueError("LLM returned empty content")
    return content


def _chat(
    messages: list[dict[str, str]],
    config: Config = CFG,
    temperature: float = 0.85,
    max_tokens: int = 2000,
    json_mode: bool = True,
) -> str:
    """Call the first healthy provider, falling back across Groq/Gemini/etc.

    If a configured model is retired (HTTP 404 / model_not_found), the provider
    is queried for currently available chat models and the request is retried
    with those, so a stale `.env` never disables the writer.
    """
    endpoints = llm_endpoints(config)
    if not endpoints:
        raise RuntimeError("No LLM endpoint configured")

    # Seed with the configured models plus any previously discovered ones,
    # skipping model IDs already known to be retired in this process.
    queue: list[LLMEndpoint] = []
    seeded: set[tuple[str, str]] = set()
    for endpoint in endpoints:
        base = normalize_base_url(endpoint.base_url)
        key = _clean_value(endpoint.api_key)
        for model in (endpoint.model, *_DISCOVERED.get((base, key), ())):
            fingerprint = (base.lower(), model.lower())
            if fingerprint in _DEAD_MODELS or fingerprint in seeded:
                continue
            seeded.add(fingerprint)
            queue.append(LLMEndpoint(endpoint.label, base, key, model))
    if not queue:
        # Discovery may have failed earlier; retry the configured models rather
        # than permanently disabling the writer.
        queue = list(endpoints)

    failures: list[str] = []
    tried: set[tuple[str, str]] = set()
    discovered: set[tuple[str, str]] = set()

    while queue:
        endpoint = queue.pop(0)
        base = normalize_base_url(endpoint.base_url)
        fingerprint = (base.lower(), endpoint.model.lower())
        if fingerprint in tried:
            continue
        tried.add(fingerprint)
        try:
            content = _chat_once(
                messages, endpoint, config, temperature, max_tokens, json_mode
            )
            if endpoint.label != "primary":
                log.info("LLM served by fallback provider: %s (%s)", endpoint.label, endpoint.model)
            return content
        except (requests.RequestException, KeyError, IndexError, ValueError, RuntimeError) as exc:
            failures.append(f"{endpoint.label}/{endpoint.model}: {exc}")
            log.warning("LLM provider %s failed (%s)", endpoint.label, exc)
            if _is_model_missing(exc):
                _DEAD_MODELS.add(fingerprint)
                cache_key = (base, endpoint.api_key)
                if cache_key not in discovered:
                    discovered.add(cache_key)
                    for model in discover_chat_models(base, endpoint.api_key, endpoint.label):
                        candidate = (base.lower(), model.lower())
                        if candidate not in tried:
                            queue.append(
                                LLMEndpoint(endpoint.label, base, endpoint.api_key, model)
                            )
    raise RuntimeError("All LLM providers failed: " + " | ".join(failures))


def _extract_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?", "", text).replace("```", "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("LLM response did not contain a JSON object")
    return json.loads(text[start : end + 1])


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?।])\s+|\n+", text or "")
    return [" ".join(p.split()) for p in parts if len(p.split()) >= 4]


def _title_case_topic(title: str) -> str:
    clean = re.sub(r"#\w+", "", title or "").strip(" -–—|")
    return clean or "यह अनसुलझा मामला"


# ---------------------------------------------------------------------------
# On-screen captions: Latin-only Roman Hinglish
# ---------------------------------------------------------------------------
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_CAPTION_ALLOWED_RE = re.compile(r"[^\x20-\x7E\u00A0-\u024F\u2018\u2019\u201c\u201d\u2013\u2014]")

# Function words that almost never survive a Hindi → Hinglish transliteration.
# If a Latin caption is dense with these, the model translated instead of
# transliterating and the caption must be rebuilt from the spoken text.
_ENGLISH_STOPWORDS = frozenset(
    """the a an and or but if of to in on at for with from by as is are was were be
    been being has have had he she it they we you his her its their our this that
    these those there here then than what when where who why how not no do does did
    can could will would should may might must into over under after before about up
    down out off again more most some any each every all both few only very just also
    own same so such too""".split()
)


def _looks_english(text: str) -> bool:
    """True when a Latin caption is likely an English translation."""
    tokens = [token.lower() for token in re.findall(r"[A-Za-z']+", str(text or ""))]
    if len(tokens) < 3:
        return False
    hits = sum(1 for token in tokens if token in _ENGLISH_STOPWORDS)
    return hits >= 2 and hits / len(tokens) >= 0.30

_DEV_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o",
    "ऍ": "e", "ऎ": "e", "ऒ": "o", "ॐ": "om",
}
_DEV_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e", "ॆ": "e", "ॊ": "o",
}
_DEV_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
    "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r",
    "ढ़": "rh", "फ़": "f", "य़": "y",
}
_DEV_VIRAMA = "्"
_DEV_ENDERS = set(" \t\n.,!?;:\"'()[]{}<>-–—/।॥")
_DEV_CONSONANT_KEYS = sorted(_DEV_CONSONANTS, key=len, reverse=True)

# Everyday Hinglish spelling fixes applied after transliteration. These are the
# forms Indian viewers actually read in captions ("nahi", not "naheen").
_HINGLISH_EXACT = {
    "naheen": "nahi", "nahin": "nahi", "nahee": "nahi",
    "kahaani": "kahani", "kahaaniyaan": "kahaniyan",
    "rikord": "record", "riport": "report",
    "galiyara": "gali", "galiyaraa": "gali", "galiyaara": "gali",
    "kuchh": "kuch", "men": "mein", "sirph": "sirf", "theen": "thi",
    "thin": "thi", "padin": "padi", "padeen": "padi", "padhi": "padi",
    "achaanak": "achanak", "gaayab": "gayab", "hotal": "hotel",
    "nanbar": "number", "kamare": "kamre", "aakhiri": "aakhri",
    "mehamaan": "mehman", "khaali": "khali", "khaalii": "khali",
    "vahaan": "wahan", "aavaaz": "aawaz", "doharaate": "doharate",
    "daravaaza": "darwaza", "daravaazaa": "darwaza",
    "daravaaja": "darwaja", "daravaajaa": "darwaja",
    "jaanata": "janta", "jaanataa": "janta",
}
_ALPHA_TOKEN = re.compile(r"^([^A-Za-z]*)([A-Za-z]+)([^A-Za-z]*)$")
_ASCII_WORD = re.compile(r"[A-Za-z]+")


def _polish_token(token: str) -> str:
    """Trim awkward transliteration endings, then apply common Hinglish forms."""
    match = _ALPHA_TOKEN.match(token)
    if not match:
        return token
    prefix, word, suffix = match.groups()
    lower = word.lower()
    fixed = _HINGLISH_EXACT.get(lower)
    if fixed is None:
        fixed = lower
        if fixed.endswith("ee") and len(fixed) > 2:
            fixed = fixed[:-2] + "i"
        elif fixed.endswith("aa") and len(fixed) > 2:
            fixed = fixed[:-1]
        elif fixed.endswith("oo") and len(fixed) > 3:
            fixed = fixed[:-1]
        fixed = _HINGLISH_EXACT.get(fixed, fixed)
    if word[:1].isupper():
        fixed = fixed[:1].upper() + fixed[1:]
    return prefix + fixed + suffix


def _romanize(text: str) -> str:
    """Approximate Devanagari → Roman Hinglish so captions never need a Hindi font."""
    source = _INVISIBLE_RE.sub("", str(text or ""))
    protected = {word.lower() for word in _ASCII_WORD.findall(source)}
    out: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        # Match the longest consonant key first so decomposed nukta forms
        # (ज + ़ → z) work as well as the precomposed letters.
        key = next(
            (cand for cand in _DEV_CONSONANT_KEYS if source.startswith(cand, index)),
            None,
        )
        if key:
            out.append(_DEV_CONSONANTS[key])
            index += len(key)
            nxt = source[index] if index < length else ""
            if nxt == _DEV_VIRAMA:
                index += 1
                continue
            if nxt in _DEV_MATRAS:
                out.append(_DEV_MATRAS[nxt])
                index += 1
                continue
            if nxt in ("ं", "ँ"):
                # Anusvara nasalises the inherent vowel: बंद → band, not bnd.
                out.append("an")
                index += 1
                continue
            # Basic schwa deletion: don't pronounce the inherent "a" at the end
            # of a word ("bahuta" -> "bahut", "yaha" -> "yah").
            if not nxt or nxt in _DEV_ENDERS:
                continue
            out.append("a")
            continue
        char = source[index]
        if char in _DEV_VOWELS:
            out.append(_DEV_VOWELS[char])
        elif char in _DEV_MATRAS:
            out.append(_DEV_MATRAS[char])
        elif char in ("ं", "ँ"):
            out.append("n")
        elif char == "ः":
            out.append("h")
        elif char == _DEV_VIRAMA:
            pass
        elif char in ("।", "॥"):
            out.append(".")
        else:
            out.append(char)
        index += 1
    tokens = "".join(out).split()
    polished: list[str] = []
    for token in tokens:
        match = _ALPHA_TOKEN.match(token)
        if match and match.group(2).lower() in protected:
            polished.append(token)
        else:
            polished.append(_polish_token(token))
    return " ".join(polished)


def _clean_caption(value: str, fallback_text: str = "") -> str:
    """Keep exact Hindi speech; reject stale Roman captions at the boundary."""
    return hindi_caption(value, fallback_text)


def _apply_captions(scenes: list[dict[str, str]]) -> list[dict[str, str]]:
    """Validate narration before TTS and retain its exact Devanagari caption."""
    for scene in scenes:
        scene["text"] = spoken_hindi(scene.get("text"))
        scene["caption"] = _clean_caption(
            scene.get("caption", ""), scene.get("text", "")
        )
    return scenes


_HINGLISH_PHRASE_FIXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bro\s+padin\b", re.IGNORECASE), "ro padi"),
    (re.compile(r"\bro\s+padeen\b", re.IGNORECASE), "ro padi"),
    (re.compile(r"\bpadin\b", re.IGNORECASE), "padi"),
    (re.compile(r"\bpadeen\b", re.IGNORECASE), "padi"),
    (re.compile(r"\btheen\b", re.IGNORECASE), "thi"),
    (re.compile(r"\bthin\b", re.IGNORECASE), "thi"),
)


def _fix_hinglish_phrases(text: str) -> str:
    """Fix known transliteration slips in a finished Hinglish caption."""
    result = str(text or "")
    for pattern, replacement in _HINGLISH_PHRASE_FIXES:
        result = pattern.sub(replacement, result)
    return result


# मांग means "demand" or "hair parting". Small writers sometimes reach for it
# when they mean a mother's ममता (affection) or गोद (lap), which reads wrong.
_WRONG_MAANG_RE = re.compile(r"मांग(\s+)(भरी|भरा|भरे|से|में|की|का|के)")
_AFFECTION_CONTEXT_RE = re.compile(r"(ममता|गोद|आंचल|प्यार|दुलार|लाड़)")

# Ghost / horror hallucinations are forbidden in the animated katha. Small LLMs
# occasionally invent them even when the source is a warm moral story, so any
# such word is softened to a safe, warm equivalent before TTS or captions.
_HORROR_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"भूतनी"), "परछाई"),
    (re.compile(r"भूतों"), "परछाइयों"),
    (re.compile(r"भूत"), "परछाई"),
    (re.compile(r"आत्माओं"), "दिलों"),
    (re.compile(r"आत्मा"), "दिल"),
    (re.compile(r"प्रेतों"), "परछाइयों"),
    (re.compile(r"प्रेत"), "परछाई"),
    (re.compile(r"पिशाच"), "परछाई"),
    (re.compile(r"जिन्न"), "सपना"),
    (re.compile(r"\bghosts?\b", re.IGNORECASE), "shadow"),
    (re.compile(r"\bspirits?\b", re.IGNORECASE), "feeling"),
    (re.compile(r"\bhaunted\b", re.IGNORECASE), "mysterious"),
    (re.compile(r"\bpossess(?:ed|ion)?\b", re.IGNORECASE), "overcome"),
)

_ANIMATED_SPEAKERS = ("hero", "mother", "villain", "narrator")
_SPEAKER_ALIASES: dict[str, str] = {
    "hero": "hero", "main": "hero", "lead": "hero", "krishna": "hero",
    "kanha": "hero", "protagonist": "hero", "child": "hero",
    "mother": "mother", "maa": "mother", "ma": "mother", "mom": "mother",
    "yashoda": "mother", "female": "mother", "woman": "mother",
    "sister": "mother", "devi": "mother",
    "villain": "villain", "rival": "villain", "enemy": "villain",
    "antagonist": "villain", "trickster": "villain", "king": "villain",
    "narrator": "narrator", "storyteller": "narrator", "sutradhar": "narrator",
    "voiceover": "narrator", "host": "narrator",
}
_DEFAULT_SPEAKER_CYCLE = (
    "narrator", "hero", "mother", "villain", "hero",
    "narrator", "hero", "villain", "mother", "narrator",
)


def normalize_speaker(value: Any, fallback: str = "narrator") -> str:
    """Map a writer's speaker tag onto the four character voices."""
    raw = str(value or "").strip().lower()
    if raw in _SPEAKER_ALIASES:
        return _SPEAKER_ALIASES[raw]
    for key, speaker in _SPEAKER_ALIASES.items():
        if key and key in raw:
            return speaker
    clean_fallback = str(fallback or "narrator").strip().lower()
    return clean_fallback if clean_fallback in _ANIMATED_SPEAKERS else "narrator"


def _sanitize_animated_text(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if "मांग" in clean:
        clean = _WRONG_MAANG_RE.sub(
            lambda match: "ममता" + match.group(1) + match.group(2), clean
        )
        if "मांग" in clean and _AFFECTION_CONTEXT_RE.search(clean):
            clean = clean.replace("मांग", "ममता")
    for pattern, replacement in _HORROR_REPLACEMENTS:
        clean = pattern.sub(replacement, clean)
    return clean


def _sanitize_animated_scenes(
    scenes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Repair मांग / horror slips and guarantee a valid speaker on every beat."""
    for index, scene in enumerate(scenes):
        scene["text"] = _sanitize_animated_text(scene.get("text", ""))
        fallback = _DEFAULT_SPEAKER_CYCLE[index % len(_DEFAULT_SPEAKER_CYCLE)]
        scene["speaker"] = normalize_speaker(scene.get("speaker"), fallback)
    return scenes



# Complete, self-contained Hindi micro-stories. Each theme is used when the
# source idea matches its triggers; every beat carries its own distinct visual
# keyword so a scene can never inherit another scene's image query. No raw
# English news title is ever spliced into a Hindi sentence.
_FALLBACK_THEMES: tuple[dict[str, Any], ...] = (
    {
        "triggers": ("snake", "serpent", "cobra", "reptile", "सांप", "सर्प"),
        "title": "जंगल के ज़हरीले सांप का अनसुलझा रहस्य",
        "keywords": (
            "snake jungle", "village well", "snake closeup",
            "old villager", "underground room", "forest path",
        ),
        "beats": (
            "उस गांव में सांपों को कभी नहीं मारा जाता था, दरवाज़े उनके नाम पर बंद होते थे।",
            "एक रात किसान ने कुएं से अपना नाम सुना, जैसे कोई नीचे से बुला रहा हो।",
            "सुबह कुएं के चारों ओर सिर्फ सांपों के निशान थे, और कोई शरीर नहीं मिला।",
            "गांव के बुज़ुर्ग ने कहा, यह सांप नहीं था, यह पीढ़ियों पुराना श्राप था।",
            "जांच में कुएं के नीचे एक बंद कमरा मिला, जिसमें ताज़ा खाना था।",
            "आज भी अमावस की रात उस कुएं से रेंगने की आवाज़ सुनाई देती है।",
        ),
    },
    {
        "triggers": (
            "lab", "laboratory", "microscope", "experiment", "science", "research",
            "लैब", "प्रयोगशाला", "माइक्रोस्कोप", "विज्ञान", "प्रयोग",
        ),
        "title": "बंद लैब के अनजाने नमूने का रहस्य",
        "keywords": (
            "science laboratory", "microscope closeup", "empty laboratory",
            "glass slides", "locked drawer", "dark corridor",
        ),
        "beats": (
            "उस लैब में रात दो बजे के बाद मशीनें खुद चलने लगती थीं।",
            "सुबह माइक्रोस्कोप के नीचे एक अनजाना नमूना मिला, जो अभी भी हिल रहा था।",
            "सीसीटीवी में वैज्ञानिक अकेले थे, पर आवाज़ किसी और की सुनाई दे रही थी।",
            "रिपोर्ट में लिखा था कि नमूना ज़िंदा है और उसे बाहर निकालने की कोशिश हुई।",
            "जिस दराज़ में स्लाइड्स थीं, वो अंदर से बंद मिली और चाबी कहीं नहीं थी।",
            "लैब आज भी बंद है, पर रात में वहां बिजली अपने आप जल जाती है।",
        ),
    },
    {
        "triggers": ("forest", "jungle", "woods", "tree", "जंगल", "वन"),
        "title": "जंगल के खाली घर का अनसुलझा रहस्य",
        "keywords": (
            "forest house", "cooking fire", "abandoned kitchen",
            "names wall", "empty chair", "forest window",
        ),
        "beats": (
            "उस जंगल के बीचों-बीच एक खाली घर था, जिसका दरवाज़ा हमेशा खुला रहता था।",
            "राहगीरों का कहना था कि अंदर से हर रात खाना पकने की खुशबू आती है।",
            "जब वन विभाग की टीम अंदर गई, तो चूल्हा गरम था और बर्तन अभी धुले हुए थे।",
            "दीवार पर उन सभी लोगों के नाम लिखे थे, जो उस जंगल में खो चुके थे।",
            "किसी को कोई शरीर नहीं मिला, बस एक कुर्सी पर ताज़ा पैरों के निशान थे।",
            "आज भी रात में उस घर की खिड़की से एक दीया जलता दिखाई देता है।",
        ),
    },
    {
        "triggers": (
            "hospital", "doctor", "patient", "surgery", "clinic", "nurse",
            "अस्पताल", "डॉक्टर", "मरीज़", "ऑपरेशन",
        ),
        "title": "अस्पताल के सील कमरे का रहस्य",
        "keywords": (
            "hospital corridor", "hospital bed", "hospital door",
            "medical records", "security camera", "hospital elevator",
        ),
        "beats": (
            "तीसरे माले पर एक कमरा था, जिसका नंबर किसी रजिस्टर में नहीं था।",
            "रात की ड्यूटी पर मरीज़ वहां से आवाज़ें सुनते थे, पर नर्स अंदर नहीं जाती थी।",
            "डॉक्टर ने दरवाज़ा खोला, तो बिस्तर पर ताज़ा चादर और गरम चाय थी।",
            "पुराने रिकॉर्ड में लिखा था कि वो कमरा सालों पहले सील हुआ था।",
            "सीसीटीवी में कोई नहीं दिखा, बस दरवाज़ा अपने आप खुलता और बंद होता रहा।",
            "अस्पताल आज भी खुला है, पर तीसरे माले की लिफ्ट रात में नहीं रुकती।",
        ),
    },
    {
        "triggers": (
            "hotel", "motel", "missing", "police", "crime", "detective",
            "murder", "guest", "होटल", "पुलिस", "गायब", "मेहमान", "कमरा",
        ),
        "title": "होटल के बंद कमरे का अनसुलझा रहस्य",
        "keywords": (
            "hotel room", "locked window", "reception register",
            "tape recorder", "hotel corridor", "police files",
        ),
        "beats": (
            "उस होटल के कमरे नंबर सात में आखिरी मेहमान ने सिर्फ तीन शब्द कहे थे।",
            "सुबह कमरा अंदर से बंद मिला, पर भीतर कोई नहीं था और खिड़की भी बंद थी।",
            "रिसेप्शन के रजिस्टर में उसका नाम नहीं था, जबकि सीसीटीवी में वो गया था।",
            "जांचकर्ताओं को एक पुरानी रिकॉर्डिंग मिली, जिसमें सिर्फ सांसें सुनाई देती हैं।",
            "तीन दिन बाद वही दरवाज़ा अचानक अंदर से खुला, ठीक रात बारह बजे।",
            "पुलिस आज भी उस मेहमान का असली नाम खोज रही है।",
        ),
    },
    {
        "triggers": (),
        "title": "उस रात का अनसुलझा रहस्य",
        "keywords": (
            "empty room", "dark hallway", "footprint floor",
            "report papers", "witness silhouette", "night street",
        ),
        "beats": (
            "उस रात के बाद उस जगह का हर रिकॉर्ड अचानक गायब हो गया।",
            "जो लोग वहां थे, वो एक ही बात दोहराते हैं: आवाज़ अंदर से आई थी।",
            "जांचकर्ताओं को कमरे में सिर्फ एक गीला पैरों का निशान मिला।",
            "रिपोर्ट में यह कभी नहीं लिखा गया कि दरवाज़ा अंदर से बंद था।",
            "एक गवाह ने वो नाम बताया, जो किसी के जन्म रिकॉर्ड में नहीं था।",
            "आज भी वहां जाने वाले कहते हैं कि पीछे रेंगने की आवाज़ आती है।",
        ),
    },
)

# Complete, self-contained Hindi multi-character micro-stories for the 2D
# katha format. Every scene carries its own speaker, emotion and gesture, and
# one consistent main character, so the animator and multi-voice TTS can stage a
# real dialogue without any AI visuals. ``character_sheet`` locks the exact
# characters an illustrator must paint, so animal / court / devotional tales
# never fall back to generic human puppets.
_DEFAULT_CHARACTER_SHEET = (
    "a brave village child in simple cotton clothes and a kind elder in a shawl, "
    "in a warm sunlit Indian village courtyard"
)
_ANIMATED_FALLBACK_THEMES: tuple[dict[str, Any], ...] = (
    {
        "triggers": (
            "krishna", "radha", "braj", "gokul", "vrindavan", "flute", "peacock",
            "devotion", "devotional", "bhakti", "temple", "diya", "kanha",
            "कृष्ण", "राधा", "बृज", "गोकुल", "वृंदावन", "बांसुरी", "मंदिर", "भक्ति",
        ),
        "character": "krishna_child",
        "character_sheet": (
            "a small joyful Krishna child with a peacock-feather crown, yellow dhoti and a "
            "bamboo flute, and his loving mother Yashoda in a red-and-gold sari, in a lush "
            "Vrindavan courtyard beside the Yamuna river"
        ),
        "title": "कृष्ण और बांसुरी की मीठी सीख",
        "keywords": (
            "krishna child flute", "vrindavan river morning", "village boy listening",
            "lost flute empty hands", "krishna asking gently", "boy describing mother lullaby",
            "yashoda watching tears", "krishna giving new flute", "boy watering thirsty calf",
            "village sunrise blessing",
        ),
        "speakers": ("narrator", "narrator", "hero", "mother", "hero", "narrator"),
        "emotions": ("curious", "emotional", "curious", "emotional", "happy", "happy"),
        "gestures": (
            "hand_on_chest", "namaste_bless", "open_palms_explain",
            "namaste_bless", "open_palms_explain", "namaste_bless",
        ),
        "beats": (
            "वृंदावन में रोज़ सुबह एक छोटा लड़का कृष्ण की बांसुरी सुनने आता।",
            "वह दूर बैठकर चुपचाप सुनता, और उसकी आँखों में शांति भर जाती।",
            "एक दिन बांसुरी खो गई, और लड़का बिना बोले घर लौट गया।",
            "कृष्ण ने धीरे से पूछा, तुम्हें बांसुरी में क्या सुनाई देता है?",
            "लड़के ने कहा, उसकी आवाज़ में मेरी मां की लोरी बसती है।",
            "कृष्ण मुस्कुराए, जो दूसरों को शांति देता है, वही सच्चा संगीत है।",
            "यशोदा दूर खड़ी सुन रही थीं, और उनकी आँखें भर आईं।",
            "कृष्ण ने लड़के को नई बांसुरी दी, और कहा, अब इसे बांटो।",
            "लड़का रोज़ प्यासे बछड़े को पानी पिलाता और सबके साथ हँसता।",
            "उस दिन से गाँव कहता है, मदद ही सबसे मीठा संगीत है।",
        ),
    },
    {
        "triggers": (
            "sage", "rishi", "guru", "ashram", "moral", "wisdom", "meditation",
            "veda", "gita", "monk", "ऋषि", "साधु", "गुरु", "आश्रम", "ज्ञान", "नैतिक",
        ),
        "character": "sage_rishi",
        "character_sheet": (
            "a wise old rishi with a white beard, saffron robe and rudraksha beads, and two "
            "young disciples in simple white clothes, in a quiet forest ashram at sunrise"
        ),
        "title": "ऋषि और मिट्टी के घड़े का पाठ",
        "keywords": (
            "sage ashram morning", "two disciples receiving pots", "clay pot locked room",
            "second pot fresh water", "thirsty travellers drinking", "first pot cracked dry",
            "second pot shining full", "guru teaching circle", "disciples bowed heads",
            "ashram sunrise blessing",
        ),
        "speakers": ("narrator", "narrator", "villain", "hero", "narrator", "narrator"),
        "emotions": ("curious", "curious", "emotional", "happy", "surprised", "happy"),
        "gestures": (
            "hand_on_chest", "open_palms_explain", "namaste_bless",
            "open_palms_explain", "open_palms_explain", "namaste_bless",
        ),
        "beats": (
            "आश्रम में ऋषि ने दो शिष्यों को एक-एक मिट्टी का घड़ा दिया।",
            "उन्होंने कहा, इसे साल भर संभालो, और रोज़ भरना भी मत भूलो।",
            "पहला शिष्य घड़े को ताले में बंद करके चुपचाप चला गया।",
            "दूसरा शिष्य उसमें रोज़ ताज़ा जल भरता और प्यासों को पिलाता।",
            "राहगीर आते, पानी पीते, और उस शिष्य को दिल से आशीर्वाद देते।",
            "साल बाद पहला घड़ा सूखा और फटा मिला, बंद कमरे में।",
            "दूसरा घड़ा भरा हुआ चमक रहा था, और उससे पानी बहता था।",
            "ऋषि बोले, ज्ञान घड़े जैसा है, बांटने से बढ़ता है।",
            "उसने आगे कहा, बंद करने से ज्ञान धीरे-धीरे सूख जाता है।",
            "दोनों शिष्यों ने सिर झुकाया, और आश्रम में ज्ञान बाँटने लगे।",
        ),
    },
    {
        "triggers": (
            "panchatantra", "fable", "lion", "mouse", "rabbit", "crow", "clever",
            "animal", "पंचतंत्र", "शेर", "चूहा", "कौवा", "जानवर", "नीति",
        ),
        "character": "modern_narrator",
        "character_sheet": (
            "a natural golden lion with a thick flowing mane and a tiny cute white forest "
            "rabbit with long soft ears, expressive Disney/Pixar faces, NO human suits, NO "
            "ties, NO modern clothes, in a lush Indian jungle with tall sal trees and a "
            "mossy stone well"
        ),
        "title": "शेर और चालाक खरगोश की कहानी",
        "keywords": (
            "lion prowling jungle", "lion roaring jungle", "rabbit deer meeting",
            "rabbit deer planning", "rabbit bowing before lion", "lion angry rabbit",
            "rabbit pointing stone well lion", "lion peering well reflection",
            "lion falling into well rabbit watching", "rabbit deer celebrating forest",
        ),
        "speakers": ("narrator", "hero", "hero", "villain", "villain", "narrator"),
        "emotions": ("surprised", "curious", "curious", "surprised", "surprised", "happy"),
        "gestures": (
            "hand_on_chest", "open_palms_explain", "namaste_bless",
            "hands_on_hips", "open_palms_explain", "namaste_bless",
        ),
        "beats": (
            "जंगल में एक घमंडी शेर रोज़ जानवरों को डराता था।",
            "वह दहाड़ता, मैं ही राजा हूँ, सब मेरी सेवा करो।",
            "सब जानवर मिलकर एक चालाक खरगोश के पास सलाह लेने पहुँचे।",
            "उन्होंने कहा, अब तुम्हीं हमें इस बड़े डर से बचाओ।",
            "खरगोश देर से पहुँचा, मासूम चेहरा बनाकर बोला, रास्ते में शेर मिला।",
            "शेर गुस्से में दहाड़ा, वह कौन है, मुझे तुरंत दिखाओ।",
            "खरगोश ने चुपचाप पुराने पत्थर के कुएँ की ओर इशारा किया।",
            "शेर कुएँ में झाँका, और अपनी ही परछाईं को दूसरा शेर समझा।",
            "वह गुर्राया, और पानी में कूद पड़ा, परछाईं के पीछे।",
            "खरगोश मुस्कुराया, ताकत बड़ी नहीं होती, चालाक दिमाग़ शेर को हराता है।",
        ),
    },
    {
        "triggers": (
            "akbar", "birbal", "court", "emperor", "riddle", "wit", "king",
            "अकबर", "बीरबल", "दरबार", "राजा", "पहेली", "बुद्धि",
        ),
        "character": "modern_narrator",
        "character_sheet": (
            "a regal Mughal emperor Akbar in a jewelled turban and cream sherwani, and the "
            "wise barefoot minister Birbal in a simple white dhoti and shawl, in a grand "
            "red-sandstone darbar hall with carved pillars"
        ),
        "title": "अकबर-बीरबल और चोर की अनोखी लकड़ी",
        "keywords": (
            "mughal court king", "stolen jewels court", "birbal holding sticks",
            "courtiers equal sticks", "thief nervous in shadows", "thief cutting stick",
            "morning court assembly", "short stick reveal", "thief bowing guilt",
            "king smiling wisdom",
        ),
        "speakers": ("narrator", "hero", "hero", "villain", "narrator", "hero"),
        "emotions": ("curious", "happy", "curious", "surprised", "surprised", "happy"),
        "gestures": (
            "hand_on_chest", "open_palms_explain", "open_palms_explain",
            "hands_on_hips", "open_palms_explain", "namaste_bless",
        ),
        "beats": (
            "अकबर के दरबार में एक रहस्यमय चोरी हुई, सब हैरान रह गए।",
            "बादशाह ने बीरबल से कहा, कोई उपाय सोचो, दरबार चुप है।",
            "बीरबल ने हर दरबारी को बराबर लंबी सुंदर लकड़ी दी।",
            "उन्होंने कहा, चोर की लकड़ी रात भर में दो इंच बढ़ जाएगी।",
            "चोर डर गया, और अंधेरे में अपनी ही लकड़ी काट बैठा।",
            "सुबह दरबार में सबकी लकड़ी बराबर थी, बस उसकी छोटी थी।",
            "बादशाह ने पूछा, यह लकड़ी छोटी कैसे हुई, बोलो सच।",
            "चोर काँपता हुआ बोला, हुज़ूर, डर से मैंने इसे काट दिया।",
            "बीरबल बोले, डर ने चोर को पहचान दी, बिना मार के न्याय।",
            "अकबर मुस्कुराए, और दरबार ने बीरबल की बुद्धि को सलाम किया।",
        ),
    },
    {
        "triggers": (),
        "character": "modern_narrator",
        "character_sheet": (
            "an old Indian farmer with a white turban and grey beard, and his two young sons "
            "in simple cotton kurtas, in a rustic village courtyard with a neem tree"
        ),
        "title": "दो बीजों की छोटी सी कहानी",
        "keywords": (
            "old farmer two sons", "seed in palm", "wooden box hidden",
            "young plant watering", "sunlight on sapling", "empty box morning",
            "fruit tree courtyard", "sons surprised", "family sharing fruit",
            "village lesson sunset",
        ),
        "speakers": ("narrator", "narrator", "villain", "hero", "narrator", "narrator"),
        "emotions": ("curious", "curious", "emotional", "happy", "surprised", "happy"),
        "gestures": (
            "hand_on_chest", "open_palms_explain", "hand_on_chest",
            "open_palms_explain", "open_palms_explain", "namaste_bless",
        ),
        "beats": (
            "एक बूढ़े किसान ने अपने दो बेटों को एक-एक बीज दिया।",
            "उसने कहा, इसे संभालो, क्योंकि इसमें तुम्हारा भविष्य छिपा है।",
            "बड़े बेटे ने बीज संदूक में रख दिया, ताकि वह सुरक्षित रहे।",
            "छोटे बेटे ने बीज बोया, रोज़ पानी दिया, धूप में बढ़ने दिया।",
            "धीरे-धीरे वह छोटा पौधा हरा-भरा होकर आँगन में झूलने लगा।",
            "एक साल बाद संदूक खाली था, और आँगन में पेड़ खड़ा था।",
            "पेड़ पर मीठे फल लगे थे, और पंछी वहाँ गीत गाते थे।",
            "बड़ा बेटा हैरान था, उसका बीज तो बस धूल बन गया।",
            "किसान बोला, जो ज्ञान बांटा नहीं जाता, वह कभी फल नहीं देता।",
            "दोनों भाई फल बाँटकर खाने लगे, और गाँव हँसता रहा।",
        ),
    },
    {
        "triggers": (),
        "character": "modern_narrator",
        "character_sheet": (
            "a poor but honest village boy in patched clothes carrying a broom, his worried "
            "mother in a faded sari, and a rich merchant in a fine maroon coat, in a small "
            "Indian village market at sunset"
        ),
        "title": "सच्चाई की छोटी सी कीमत",
        "keywords": (
            "village boy sweeping shop", "worried mother advice", "merchant dropping coin",
            "gold coin on floor", "boy returning coin", "mother proud smile",
            "merchant offering reward", "boy shaking head", "village children listening",
            "honest sunset blessing",
        ),
        "speakers": ("narrator", "mother", "villain", "hero", "mother", "narrator"),
        "emotions": ("curious", "emotional", "curious", "surprised", "happy", "emotional"),
        "gestures": (
            "hand_on_chest", "namaste_bless", "hands_on_hips",
            "open_palms_explain", "hand_on_chest", "namaste_bless",
        ),
        "beats": (
            "छोटे से गाँव में एक लड़का रोज़ सुबह दुकान पर झाड़ू लगाता।",
            "उसकी माँ ने प्यार से कहा, बेटा, कभी झूठ मत बोलना।",
            "एक दिन दुकानदार ने सोने का सिक्का ज़मीन पर गिरा दिया।",
            "वह लड़के को परखना चाहता था, इसलिए चुपचाप देखता रहा।",
            "लड़के ने सिक्का उठाया, और बिना एक पल सोचे लौटा दिया।",
            "दुकानदार मुस्कुराया और बोला, तुम्हारी ईमानदारी ही तुम्हारी असली पूंजी है।",
            "उसने लड़के को सोने का सिक्का तोहफ़े में देने की सोची।",
            "लड़के ने कहा, यह मेरा नहीं, मैं सिर्फ अपना काम करूँगा।",
            "गाँव के बच्चे उसे सुनते, और सच बोलना सीखने लगे।",
            "सूरज ढलते ही गाँव ने कहा, सच ही सबसे बड़ा धन है।",
        ),
    },
    {
        "triggers": (),
        "character": "modern_narrator",
        "character_sheet": (
            "two young village friends in simple cotton clothes carrying a wooden plank, on "
            "a forest path beside a rain-swollen river at dusk"
        ),
        "title": "मित्रता का बड़ा सबक",
        "keywords": (
            "two friends forest path", "rain swollen river", "broken wooden bridge",
            "one friend slipping", "hand reaching out", "both pulling together",
            "village lantern evening", "friends laughing relief", "elder blessing them",
            "river dawn calm",
        ),
        "speakers": ("narrator", "hero", "villain", "mother", "hero", "narrator"),
        "emotions": ("curious", "happy", "surprised", "emotional", "happy", "emotional"),
        "gestures": (
            "hand_on_chest", "open_palms_explain", "hands_on_hips",
            "namaste_bless", "open_palms_explain", "namaste_bless",
        ),
        "beats": (
            "दो दोस्त हर शाम जंगल के रास्ते गाँव लौटते थे।",
            "बारिश से नदी चढ़ आई, और पुल का तख़्ता टूट गया।",
            "पहले दोस्त ने कहा, मैं अकेला जल्दी पार हो जाऊँगा।",
            "दूसरा दोस्त पीछे रुका, और चुपचाप बहती धार देखने लगा।",
            "अचानक उसका पैर फिसला, और वह ठंडे पानी में गिरने लगा।",
            "पहले दोस्त ने पीछे मुड़कर हाथ बढ़ाया, बिना एक पल सोचे।",
            "दोनों ने कसकर एक-दूसरे को खींचा, और किनारे पर आ गए।",
            "गाँव पहुँचकर दोनों हँसे, और काँपते हाथों में लालटेन जलाई।",
            "गाँव के बुज़ुर्ग बोले, सच्चा दोस्त मुश्किल में साथ खड़ा रहता है।",
            "सुबह नदी शांत थी, और दोनों दोस्त फिर साथ चले।",
        ),
    },
)

ANIMATED_FILLERS = (
    "उसकी आँखों में एक नई उम्मीद की छोटी सी रोशनी जल उठी थी।",
    "धीरे-धीरे उसकी छोटी सी दुनिया बदलने लगी थी।",
    "लोग उसकी बातें याद रखने लगे और दिल से सुनने लगे।",
    "समय बीतता गया, पर उस दिन की बात कभी नहीं भूली।",
    "हर सुबह वह उसी जगह लौटकर एक नया सबक सीखता था।",
    "दिल से की गई छोटी मदद कभी बेकार नहीं जाती।",
    "जो प्यार से बोया जाता है, वही सबसे मीठा फल देता है।",
    "उसने मुस्कुराकर कहा, अब मैं सब समझ गया हूँ।",
)

# ---------------------------------------------------------------------------
# Action-synced SFX
#
# Every micro-scene gets one cue the sound designer mixes at its cut. The cue is
# inferred from the Hindi action words (plus the English visual prompt for
# writer-supplied scenes), so the loudest moment of a beat is also the loudest
# moment of the edit: a lion's दहाड़ roars, a कुआँ splashes, a clever जवाब
# chimes, and a sudden डर gets a rising suspense sting.
# ---------------------------------------------------------------------------
_ANIMATED_SFX_TERMS: dict[str, tuple[str, ...]] = {
    "roar": (
        "दहाड़", "दहाड़ा", "दहाड़ता", "गुर्रा", "गुर्राया", "गुर्राता", "गरज",
        "गरजा", "roar", "roars", "roared", "growl", "growls", "bellow",
    ),
    "splash": (
        "छपाक", "कूद", "कूदा", "कूदी", "कूद पड़ा", "गिरा", "गिरी", "गिर पड़ा",
        "बौछार", "splash", "splashes", "splashdown", "jump", "jumps", "jumped",
        "fall", "falls", "fell",
    ),
    "suspense": (
        "अचानक", "डर", "डरा", "डराता", "खतरा", "खतरे", "सन्नाटा", "भय", "काँप",
        "कांप", "suspense", "danger", "sudden", "fear", "afraid", "silence",
        "shadow", "shadows",
    ),
    "chime": (
        "चालाकी", "चालाक", "सोचा", "सोच", "समझ", "समझा", "समझी", "योजना", "जवाब",
        "उपाय", "मुस्कुरा", "मुस्कुराया", "सीख", "बुद्धि", "clever", "idea",
        "ideas", "plan", "plans", "answer", "smile", "smiled", "lesson", "wisdom",
    ),
}
# Mere presence of a character or prop (a lion in every Panchatantra beat, a
# well in every act) must not stamp the same cue ten times. These are only used
# when no beat-specific action word is present.
_ANIMATED_SFX_PRESENCE: dict[str, tuple[str, ...]] = {
    "roar": (
        "शेर", "सिंह", "भालू", "शावक", "lion", "lion's", "tiger", "bear", "beast",
    ),
    "splash": (
        "कुआँ", "कुएँ", "कुआं", "कुएं", "पानी", "नदी", "तालाब", "बारिश",
        "well", "water", "river", "pond", "rain",
    ),
    "suspense": ("अंधेरा", "रात", "dark", "night", "gloom"),
    "chime": ("ज्ञान", "कहानी", "wisdom", "story"),
}
_ANIMATED_SFX_VALID = ("roar", "splash", "suspense", "whoosh", "chime", "paper_whoosh", "pop", "ding")


def _animated_sfx_guess(scene: dict[str, Any]) -> tuple[str, bool]:
    """Return ``(cue, from_action)`` for one scene.

    ``from_action`` is True when a concrete beat verb (दहाड़, कूद, अचानक,
    चालाकी …) matched, so repeated cues can be thinned without muting the two or
    three real money moments of the story.
    """
    explicit = str(scene.get("sfx") or scene.get("sfx_cue") or "").strip().lower()
    if explicit in _ANIMATED_SFX_VALID:
        return explicit, True
    haystack = " ".join(
        str(scene.get(key) or "")
        for key in ("text", "keywords", "visual_prompt", "image_prompt")
    ).lower()
    for cue in ("roar", "splash", "suspense", "chime"):
        if any(term in haystack for term in _ANIMATED_SFX_TERMS[cue]):
            return cue, True
    for cue in ("roar", "splash", "suspense", "chime"):
        if any(term in haystack for term in _ANIMATED_SFX_PRESENCE[cue]):
            return cue, False
    return "whoosh", False


def infer_animated_sfx(scene: dict[str, Any]) -> str:
    """Pick the best action-synced cue for one micro-scene.

    An explicit ``sfx`` from the writer always wins when it is valid. Otherwise
    the spoken Hindi text, keywords and English visual prompt are scanned in
    priority order (roar → splash → suspense → chime) using beat verbs first and
    character/prop presence only as a fallback. The last resort is a soft
    transition whoosh.
    """
    return _animated_sfx_guess(scene)[0]


def _animated_sfx_sequence(scenes: list[dict[str, Any]]) -> list[str]:
    """Assign every scene a cue and thin back-to-back duplicates.

    A duplicate is only rewritten when the *earlier* beat matched on presence
    rather than action, so the real दहाड़ / छपाक moments always keep their sound
    while the setup beats around them get a light whoosh instead of the same
    effect four seconds later.
    """
    guesses = [_animated_sfx_guess(scene) for scene in scenes]
    cues: list[str] = []
    for index, (cue, action) in enumerate(guesses):
        previous = cues[-1] if cues else ""
        following = guesses[index + 1][0] if index + 1 < len(guesses) else ""
        if not action and cue in (previous, following):
            cue = "whoosh"
        cues.append(cue)
    for scene, cue in zip(scenes, cues):
        scene["sfx"] = cue
    return cues


# 2.5D camera choreography and light grade. The writer usually supplies both,
# but every beat must still get a valid move so the renderer never falls back to
# a flat zoom: an impact SFX always earns a shake, and the opening/closing beats
# drift (calm establish → warm victory).
_ANIMATED_CAMERA_VALID = (
    "push_in", "pull_back", "pan_left", "pan_right", "shake_impact", "float_drift"
)
_ANIMATED_MOOD_VALID = (
    "golden_morning", "tense_crimson", "mystic_moonlight", "victory_sunburst"
)
_ANIMATED_CAMERA_CYCLE = (
    "float_drift", "push_in", "pan_right", "push_in", "pan_left",
    "pull_back", "pan_right", "shake_impact", "push_in", "pull_back",
)
_ANIMATED_MOOD_TERMS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("रात", "चाँद", "तारे", "night", "moon", "moonlit"), "mystic_moonlight"),
    (("गुस्सा", "खतरा", "आग", "लड़ाई", "danger", "anger", "fire", "fight"), "tense_crimson"),
    (("जीत", "खुशी", "हर्ष", "victory", "won", "celebrat"), "victory_sunburst"),
)


def _animated_mood(scene: dict[str, Any], position: int, total: int) -> str:
    explicit = str(scene.get("mood_light") or "").strip().lower()
    if explicit in _ANIMATED_MOOD_VALID:
        return explicit
    haystack = " ".join(
        str(scene.get(key) or "")
        for key in ("text", "caption", "keywords", "visual_prompt")
    ).lower()
    for terms, mood in _ANIMATED_MOOD_TERMS:
        if any(term in haystack for term in terms):
            return mood
    if total > 1 and position == total - 1:
        # The payoff beat is always warm and radiant.
        return "victory_sunburst"
    return "golden_morning"


def _apply_animated_motion(scenes: list[dict[str, Any]]) -> None:
    """Give every beat a valid 2.5D camera move and a continuity light grade."""
    total = len(scenes)
    for position, scene in enumerate(scenes):
        move = str(scene.get("camera_motion") or "").strip().lower()
        if move not in _ANIMATED_CAMERA_VALID:
            sfx = str(scene.get("sfx") or "").strip().lower()
            move = (
                "shake_impact"
                if sfx in ("roar", "splash")
                else _ANIMATED_CAMERA_CYCLE[position % len(_ANIMATED_CAMERA_CYCLE)]
            )
        scene["camera_motion"] = move
        scene["mood_light"] = _animated_mood(scene, position, total)


_CRAFT_KINDS = {"hero", "boss", "narrator", "mother", "sage", "king", "krishna",
                "lion", "rabbit", "mouse", "crow", "deer", "object"}
_CRAFT_PROPS = {"magnifier", "calendar", "trophy", "comparison", "clock", "spotlight", "well", "none"}


def apply_craft_fields(scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize local staging with stable cast identities and removal state.

    English enums stay internal; every spoken/displayed string is Hindi.
    The full story character sheet is never treated as a shot's cast list.
    """
    identities: dict[str, dict[str, str]] = {}
    removed: set[str] = set()
    for index, scene in enumerate(scenes):
        scene["text"] = spoken_hindi(scene.get("text"))
        scene["caption"] = scene["text"]
        visual = str(scene.get("visual_prompt") or scene.get("keywords") or "").lower()
        text = scene["text"]
        stage = str(scene.get("stage") or "").lower()
        if stage not in {"daylight", "room", "night", "newsroom", "lab"}:
            if re.search(r"\b(night|moon)\b|(?:रात|चाँद)(?:\s|।|$)", visual + " " + text):
                stage = "night"
            elif re.search(r"lab|science|प्रयोग|वैज्ञानिक", visual + " " + text):
                stage = "lab"
            elif re.search(r"news|report|खबर|समाचार", visual + " " + text):
                stage = "newsroom"
            elif re.search(r"room|office|court|कमरे|दफ्तर|दरबार", visual + " " + text):
                stage = "room"
            else:
                stage = "daylight"
        scene["stage"] = stage
        scene["badge"] = hindi_label(scene.get("badge"), " ".join(text.split()[:3]), limit=32)
        emotion = str(scene.get("emotion") or "thinking").lower()
        emotion = {"curious": "thinking", "surprised": "shocked", "emotional": "sad"}.get(emotion, emotion)
        scene["emotion"] = emotion if emotion in {"happy", "shocked", "angry", "sad", "thinking"} else "thinking"
        gesture = str(scene.get("gesture") or "").lower()
        gesture = {"open_palms_explain": "point", "hand_on_chest": "think", "hands_on_hips": "idle", "namaste_bless": "wave"}.get(gesture, gesture)
        scene["gesture"] = gesture if gesture in {"wave", "point", "hands_up", "think", "idle"} else ("hands_up" if emotion == "shocked" else "point")
        raw_cast = scene.get("cast")
        if not isinstance(raw_cast, list) or not raw_cast:
            kinds = [kind for kind in ("lion", "rabbit", "mouse", "crow", "deer") if re.search(rf"\b{kind}\b", visual)]
            if not kinds:
                kinds = [{"krishna_child": "krishna", "sage_rishi": "sage"}.get(str(scene.get("character")), "narrator" if scene.get("speaker") == "narrator" else "hero")]
            raw_cast = [{"id": kind, "kind": kind, "role": "villain" if kind == "lion" else "hero" if kind in {"rabbit", "mouse", "krishna"} else scene.get("speaker", "narrator")} for kind in kinds]
        cast = []
        for actor in raw_cast[:3]:
            if not isinstance(actor, dict):
                continue
            kind = str(actor.get("kind") or "hero").lower()
            kind = kind if kind in _CRAFT_KINDS else "hero"
            identity = str(actor.get("id") or kind)[:40]
            if identity in removed:
                continue
            locked = identities.setdefault(identity, {
                "id": identity, "kind": kind,
                "role": normalize_speaker(actor.get("role"), "hero"),
            })
            if locked not in cast:
                cast.append(dict(locked))
        scene["cast"] = cast
        prop = str(scene.get("prop") or "").lower()
        if prop not in _CRAFT_PROPS:
            prop = "well" if "well" in visual or "कुएँ" in text else "comparison" if "फर्क" in text else "magnifier" if "सच" in text else "clock" if "समय" in text else "spotlight"
        scene["prop"] = prop
        cue = str(scene.get("sfx") or "")
        scene["sfx"] = {"whoosh": "paper_whoosh", "chime": "ding"}.get(cue, cue) if cue in _ANIMATED_SFX_VALID else ("paper_whoosh", "pop", "ding", "suspense")[index % 4]
        defeated = scene.get("defeated")
        if isinstance(defeated, list):
            removed.update(str(item) for item in defeated)
        if ("कूद" in text or "गिर" in text) and ("पानी" in text or "कुएँ" in text):
            removed.update(a["id"] for a in cast if a["role"] == "villain")
        if index == len(scenes) - 1 and removed:
            survivors = [a for a in cast if a["role"] != "villain"]
            if not survivors:
                survivors = [dict(a) for key, a in identities.items() if key not in removed and a["role"] == "hero"][:2]
            scene["cast"] = survivors
            scene["mood_light"] = "victory_sunburst"
            scene["visual_prompt"] = "establishing wide shot, only " + " and ".join(a["kind"] for a in survivors) + " celebrating with friends, paper-cutout craft stage"

FALLBACK_FILLERS = (
    "कमरे की हर घड़ी एक ही मिनट पर रुकी थी।",
    "उस रात किसी के चेक-इन का कोई रिकॉर्ड नहीं मिला।",
    "रिकॉर्डिंग चीख से ग्यारह सेकंड पहले खत्म हो जाती है।",
    "दूसरी तलाशी में कमरा बिल्कुल वैसा ही मिला।",
    "एक गवाह ने ऐसा नाम बताया जो किसी के पास नहीं था।",
    "नक्शे पर एक ऐसी इमारत थी जो कभी बनी ही नहीं।",
    "सुबह होते-होते उसका हर निशान गायब था।",
    "बत्तियाँ जल रही थीं, लेकिन गलियारा पूरी तरह खाली था।",
    "हर आईने में एक अलग चेहरा दिख रहा था।",
    "फोन की घंटी बजी, लेकिन कॉल कोई नहीं था।",
    "दरवाज़े के बाहर पैरों के निशान अचानक खत्म हो गए।",
    "जिस कुर्सी पर वो बैठा था, वो अब भी गरम थी।",
)


def _scene_words(scenes: list[dict[str, str]]) -> int:
    return sum(len(scene.get("text", "").split()) for scene in scenes)


def _story_image(keywords: str) -> str:
    """Build a usable dark-cinematic image prompt from plain stock keywords."""
    base = " ".join((keywords or "empty hallway at night").split())
    return f"{base}, dark moody cinematic digital art, dramatic shadows, 9:16 vertical, no text"


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?।॥])\s+")


def _trim_scene_to_words(text: str, max_words: int) -> str:
    """Keep whole leading sentences only — never slice a scene mid-sentence."""
    clean = " ".join(str(text or "").split())
    sentences = [part.strip() for part in _SENTENCE_SPLIT.split(clean) if part.strip()]
    if len(sentences) <= 1:
        return clean

    kept: list[str] = []
    for sentence in sentences:
        candidate = " ".join(kept + [sentence])
        if kept and len(candidate.split()) > max_words:
            break
        kept.append(sentence)
    return " ".join(kept) if kept else clean


def _sentence_join(base: str, addition: str) -> str:
    """Append a complete sentence without gluing it to an unterminated clause."""
    head = " ".join(str(base or "").split())
    tail = " ".join(str(addition or "").split())
    if not tail:
        return head
    if head and head[-1] not in ".!?।॥":
        head = f"{head}।"
    return f"{head} {tail}".strip()


def fit_word_budget(
    scenes: list[dict[str, str]],
    low: int = 70,
    high: int = 90,
    max_scenes: int = 6,
    min_scenes: int = 5,
    fillers: tuple[str, ...] | list[str] | None = None,
) -> list[dict[str, str]]:
    """Keep the spoken script inside the 30–38 second story window."""
    if not scenes:
        return scenes

    filler_pool = list(fillers or FALLBACK_FILLERS)
    random.shuffle(filler_pool)

    def _insert_beat(filler: str) -> None:
        insert_at = max(1, len(scenes) - 1)
        source = scenes[min(insert_at, len(scenes) - 1)]
        keyword = source.get("keywords") or scenes[0].get("keywords") or "empty hallway at night"
        image_prompt = source.get("image_prompt") or _story_image(keyword)
        beat = {"text": filler, "keywords": keyword, "image_prompt": image_prompt}
        # Animation tags must survive padding, otherwise the illustration would
        # switch character, speaker, framing or emotion between inserted beats.
        for tag in ("speaker", "emotion", "gesture", "character", "visual_prompt", "character_sheet", "sfx"):
            if source.get(tag):
                beat[tag] = source[tag]
        scenes.insert(insert_at, beat)

    # First reach the five-beat minimum so short transcripts still tell a story.
    guard = 0
    while len(scenes) < min_scenes and guard < 8:
        guard += 1
        filler = filler_pool.pop(0) if filler_pool else None
        if not filler:
            break
        _insert_beat(filler)

    # Then pad the spoken script to the 70-word floor. Once the scene cap is hit,
    # extend the shortest middle beat instead of adding a seventh scene.
    guard = 0
    while _scene_words(scenes) < low and guard < 24:
        guard += 1
        filler = filler_pool.pop(0) if filler_pool else None
        if not filler:
            break
        if len(scenes) < max_scenes:
            _insert_beat(filler)
            continue
        middle = range(1, len(scenes) - 1)
        target = min(middle, key=lambda i: len(scenes[i].get("text", "").split()))
        scenes[target]["text"] = _sentence_join(
            scenes[target]["text"], filler
        )

    # Drop the longest middle scene while over budget, keeping hook, twist and loop.
    guard = 0
    while _scene_words(scenes) > high and len(scenes) > min_scenes and guard < 12:
        guard += 1
        drop = max(
            range(1, len(scenes) - 1),
            key=lambda i: len(scenes[i].get("text", "").split()),
        )
        scenes.pop(drop)

    if _scene_words(scenes) > high:
        # Trim whole trailing sentences from the longest beats, never words, so
        # no scene ever ends mid-sentence. Keep the hook and the final loop.
        middle = list(range(1, len(scenes) - 1))
        order = sorted(
            middle or list(range(len(scenes))),
            key=lambda i: len(scenes[i].get("text", "").split()),
            reverse=True,
        )
        order += [i for i in range(len(scenes)) if i not in order]
        for index in order:
            if _scene_words(scenes) <= high:
                break
            text = scenes[index].get("text", "")
            excess = _scene_words(scenes) - high
            target_words = max(1, len(text.split()) - excess)
            trimmed = _trim_scene_to_words(text, target_words)
            if trimmed and trimmed != text:
                scenes[index]["text"] = trimmed

    return scenes


def _storybook_image(keywords: str) -> str:
    """Warm painted illustration prompt for one illustrated storybook scene."""
    base = " ".join((keywords or "warm village scene").split())
    return (
        f"{base}, warm storybook digital painting, soft golden light, "
        "gentle devotional mood, 9:16 vertical, no text"
    )


def _pick_animated_theme(idea: dict[str, Any]) -> dict[str, Any]:
    """Match a moral / devotional fallback theme to the source idea.

    When nothing matches, rotate through the triggerless themes using a stable
    hash of the idea so consecutive fallback runs do not all tell the same tale.
    """
    text = " ".join(
        str(idea.get(key) or "") for key in ("title", "transcript", "description", "summary")
    ).lower()
    for theme in _ANIMATED_FALLBACK_THEMES:
        triggers = theme.get("triggers") or ()
        if triggers and any(trigger in text for trigger in triggers):
            return theme
    generic = [t for t in _ANIMATED_FALLBACK_THEMES if not t.get("triggers")]
    if not generic:
        return _ANIMATED_FALLBACK_THEMES[-1]
    key = str(idea.get("id") or idea.get("title") or idea.get("transcript") or "katha")
    return generic[sum(ord(ch) for ch in key) % len(generic)]


def animated_fallback_package(idea: dict[str, Any]) -> dict[str, Any]:
    """Zero-cost Hindi moral story used when no LLM is configured for 2D mode.

    Every scene carries the animation/illustration tags the renderer reads, and
    one character is kept for the whole story so the art stays consistent.
    """
    theme = _pick_animated_theme(idea)
    beats = list(theme["beats"])
    keywords = list(theme["keywords"])
    character = str(theme.get("character") or "modern_narrator")
    character_sheet = str(theme.get("character_sheet") or _DEFAULT_CHARACTER_SHEET)
    emotions = list(theme.get("emotions") or ("curious",) * 6)
    gestures = list(
        theme.get("gestures")
        or ("hand_on_chest", "open_palms_explain", "namaste_bless") * 2
    )
    speakers = list(theme.get("speakers") or _DEFAULT_SPEAKER_CYCLE)

    frames = (
        "wide shot", "medium shot", "over-the-shoulder", "dramatic close-up",
        "medium shot", "wide shot", "over-the-shoulder", "dramatic close-up",
        "medium shot", "wide shot",
    )
    scenes: list[dict[str, Any]] = []
    for position, (text, keyword) in enumerate(zip(beats[:10], keywords[:10])):
        # The character sheet is prepended once by the renderer, so the scene
        # prompt only describes this beat's action, framing and light.
        visual = (
            f"{keyword}, {frames[position % len(frames)]}, expressive faces, "
            "warm golden light, rich storybook illustration"
        )
        scenes.append(
            {
                "text": text,
                "keywords": keyword,
                "image_prompt": _storybook_image(keyword),
                "visual_prompt": visual,
                "character_sheet": character_sheet,
                "speaker": speakers[position % len(speakers)],
                "emotion": emotions[position % len(emotions)],
                "gesture": gestures[position % len(gestures)],
                "character": character,
            }
        )
    scenes = fit_word_budget(
        scenes[:10], low=100, high=120, max_scenes=10, min_scenes=10,
        fillers=ANIMATED_FILLERS,
    )
    scenes = _sanitize_animated_scenes(scenes)
    # Cue each beat after the budget pass so adjacent duplicates are thinned on
    # the final scene list.
    _animated_sfx_sequence(scenes)
    _apply_animated_motion(scenes)
    scenes = _apply_captions(scenes)
    apply_craft_fields(scenes)

    script = " ".join(scene["text"] for scene in scenes)
    topic = _title_case_topic(idea.get("title", ""))
    if _DEVANAGARI_RE.search(topic) and len(topic) <= 70:
        display_title = topic
    else:
        display_title = theme["title"]

    ascii_words = [w for w in re.findall(r"[A-Za-z]{4,}", " ".join(keywords))][:6]
    tags = list(
        dict.fromkeys(
            ascii_words + ["hindi", "kahani", "moral", "devotional", "shorts", "viral"]
        )
    )
    return {
        "title": truncate(f"{display_title} #Shorts", 92),
        "description": truncate(
            f"{display_title} — एक छोटी सी कहानी, जो दिल को छू जाए। "
            "#Shorts #Hindi #Moral",
            290,
        ),
        "tags": tags[:12],
        "scenes": scenes,
        "script": script,
        "character_sheet": character_sheet,
        "angle": "2D Moral Story",
        "video_mode": "animated_2d",
        "fallback": True,
    }


_MOTION_WIDGET_ORDER = ("stat", "steps", "comparison", "metric", "typo", "tip")
_MOTION_WIDGET_ALIASES: dict[str, str] = {
    "stat": "stat", "stats": "stat", "counter": "stat", "number": "stat",
    "metric_number": "stat", "kpi": "stat", "big_number": "stat",
    "steps": "steps", "step": "steps", "workflow": "steps", "process": "steps",
    "howto": "steps", "how_to": "steps", "checklist": "steps",
    "comparison": "comparison", "compare": "comparison", "versus": "comparison",
    "vs": "comparison", "before_after": "comparison", "beforeafter": "comparison",
    "metric": "metric", "ring": "metric", "gauge": "metric", "progress": "metric",
    "percentage": "metric", "score": "metric",
    "typo": "typo", "quote": "typo", "text": "typo", "kinetic": "typo",
    "statement": "typo", "bigidea": "typo", "big_idea": "typo",
    "tip": "tip", "advice": "tip", "cta": "tip", "insight": "tip",
    "protip": "tip", "pro_tip": "tip",
}
_MOTION_METRIC_DEFAULTS: dict[str, tuple[str, str, str]] = {
    "stat": ("0", "20%", "दर्शक"),
    "comparison": ("5%", "80%", "फ़ायदा"),
    "metric": ("0%", "90%", "नतीजा"),
}
_MOTION_STEP_DEFAULTS: dict[str, str] = {
    "steps": "तीन आसान कदम",
    "comparison": "पुराना बनाम नया",
    "metric": "बढ़ता भरोसा",
    "typo": "बड़ी बात",
    "tip": "आज ही शुरू करो",
}
_MOTION_BADGES: dict[str, str] = {
    "stat": "BIG NUMBER",
    "steps": "HOW IT WORKS",
    "comparison": "BEFORE / AFTER",
    "metric": "PROOF POINT",
    "typo": "THE BIG IDEA",
    "tip": "NEXT STEP",
}
_MOTION_SFX: dict[str, str] = {
    "stat": "pop",
    "steps": "click",
    "comparison": "whoosh",
    "metric": "pop",
    "typo": "whoosh",
    "tip": "click",
}
_MOTION_SFX_VALID = ("whoosh", "pop", "click", "thud")

_METRIC_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kKmMxX%]?)\s*$")

# Spoken-number lock: metric cards must reflect numbers present in narration.
_HI_NUM_WORDS: dict[str, float] = {
    "शून्य": 0, "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5,
    "छह": 6, "छः": 6, "सात": 7, "आठ": 8, "नौ": 9, "दस": 10, "ग्यारह": 11,
    "बारह": 12, "तेरह": 13, "चौदह": 14, "पंद्रह": 15, "पन्द्रह": 15, "सोलह": 16,
    "सत्रह": 17, "अठारह": 18, "उन्नीस": 19, "बीस": 20, "पच्चीस": 25, "तीस": 30,
    "पैंतीस": 35, "चालीस": 40, "पैंतालीस": 45, "पचास": 50, "साठ": 60, "सत्तर": 70,
    "अस्सी": 80, "नब्बे": 90, "सौ": 100, "हजार": 1000, "हज़ार": 1000,
    "लाख": 100000, "करोड़": 10000000, "आधा": 0.5, "डेढ़": 1.5, "ढाई": 2.5,
}
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _spoken_metric_values(text: str) -> list[tuple[float, str]]:
    """Return (number, unit) values explicitly spoken in Hindi narration."""
    normalized = str(text or "").translate(_DEVANAGARI_DIGITS)
    found: list[tuple[float, str]] = []
    for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(%|प्रतिशत|x|X|गुना|k|K|m|M)?", normalized):
        number = float(match.group(1))
        marker = (match.group(2) or "").lower()
        unit = "%" if marker in {"%", "प्रतिशत"} else "x" if marker in {"x", "गुना"} else marker
        found.append((number, unit))
    if found:
        return found
    for word in re.findall(r"[\u0900-\u097F]+", normalized):
        if word in _HI_NUM_WORDS:
            number = _HI_NUM_WORDS[word]
            unit = "%" if "प्रतिशत" in normalized else "x" if "गुना" in normalized else ""
            found.append((number, unit))
    seen: set[tuple[float, str]] = set()
    result = []
    for item in found:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _format_locked_metric(number: float, unit: str) -> str:
    if unit == "%":
        value = int(number) if float(number).is_integer() else round(number, 1)
        return f"{value}%"
    if unit == "x":
        value = int(number) if float(number).is_integer() else round(number, 1)
        return f"{value}x"
    if unit in {"k", "m"}:
        value = int(number) if float(number).is_integer() else round(number, 1)
        return f"{value}{unit.upper()}"
    value = int(number) if float(number).is_integer() else round(number, 1)
    if abs(value) >= 1000:
        return f"{value:,}"
    return str(value)


def _lock_scene_metrics(scene: dict[str, Any]) -> None:
    """Force numeric cards to match numbers spoken in the scene."""
    widget = str(scene.get("widget_type") or "")
    if widget not in {"stat", "comparison", "metric"}:
        return
    spoken = f"{scene.get('text', '')} {scene.get('caption', '')}"
    values = _spoken_metric_values(spoken)
    if not values:
        # No explicit number found: keep widget layout but do not invent a counter.
        # Leave metric fields as-is only if they already appear in text; otherwise blank.
        return
    if len(values) == 1:
        number, unit = values[0]
        to_text = _format_locked_metric(number, unit)
        scene["metric_from"] = _format_locked_metric(0, unit)
        scene["metric_to"] = to_text
        return
    first_n, first_u = values[0]
    second_n, second_u = values[1]
    unit = first_u or second_u
    scene["metric_from"] = _format_locked_metric(first_n, first_u or unit)
    scene["metric_to"] = _format_locked_metric(second_n, second_u or unit)


def _metric_parts(raw: Any) -> tuple[float, str] | None:
    """Parse ``47.1K`` / ``94%`` / ``2.5x`` into ``(number, unit)``."""
    text = str(raw or "").replace(",", "").replace("_", "").strip()
    match = _METRIC_RE.match(text)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    unit = match.group(2).lower()
    return number, unit


def _format_metric(number: float, unit: str) -> str:
    if unit == "%":
        return f"{max(0.0, min(100.0, number)):.0f}%"
    if unit == "x":
        return f"{max(1.0, min(20.0, number)):.1f}x".replace(".0x", "x")
    if unit == "k":
        return f"{max(0.1, min(999.0, number)):.1f}K".replace(".0K", "K")
    if unit == "m":
        # Grounded ceiling: never 29M or other fantasy reach numbers.
        return f"{max(0.1, min(5.0, number)):.1f}M".replace(".0M", "M")
    whole = int(round(max(0.0, number)))
    if whole >= 1_000_000:
        return _format_metric(whole / 1_000_000, "m")
    if whole >= 1_000:
        return _format_metric(whole / 1_000, "k")
    return str(whole)


def _metric_within_bounds(number: float, unit: str) -> bool:
    """Reject fantasy reach numbers before they can be clamped into a lie."""
    if unit == "%":
        return 0 <= number <= 100
    if unit == "x":
        return 1 <= number <= 20
    if unit == "k":
        return 0 < number <= 999
    if unit == "m":
        return 0 < number <= 5
    if unit == "":
        return 0 <= number <= 5_000_000
    return False


def _grounded_metric_pair(
    raw_from: Any, raw_to: Any, default_from: str, default_to: str
) -> tuple[str, str]:
    """Clamp a from→to pair to realistic, unit-consistent growth metrics."""
    parsed_from = _metric_parts(raw_from)
    parsed_to = _metric_parts(raw_to)
    if not parsed_from or not parsed_to:
        return default_from, default_to

    from_number, from_unit = parsed_from
    to_number, to_unit = parsed_to

    # Unit families must match. Counts (K/M) may convert into each other.
    if from_unit != to_unit:
        if {from_unit, to_unit} <= {"k", "m"}:
            if from_unit == "m":
                from_number *= 1_000
                from_unit = "k"
            if to_unit == "m":
                to_number *= 1_000
                to_unit = "k"
            if to_number < 1_000:
                to_unit = "k"
            else:
                from_number /= 1_000
                to_number /= 1_000
                from_unit = to_unit = "m"
        else:
            return default_from, default_to

    # Reject out-of-range values outright. Clamping 29M to 5M would silently
    # turn a fantasy metric into a different, equally ungrounded claim.
    if not (
        _metric_within_bounds(from_number, from_unit)
        and _metric_within_bounds(to_number, to_unit)
    ):
        return default_from, default_to

    # Percentages and multipliers must stay in range and must grow.
    if from_number >= to_number:
        return default_from, default_to

    return _format_metric(from_number, from_unit), _format_metric(to_number, to_unit)


def _motion_widget(value: Any, index: int) -> str:
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    widget = _MOTION_WIDGET_ALIASES.get(raw)
    if widget:
        return widget
    return _MOTION_WIDGET_ORDER[index % len(_MOTION_WIDGET_ORDER)]


def _as_list(value: Any, limit: int = 0) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[|;,/]", value)
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        parts = []
    items = [str(part).strip() for part in parts if str(part).strip()]
    return items[:limit] if limit else items


def _sanitize_motion_scenes(scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Guarantee one valid, unique widget per beat plus usable card fields."""
    used: set[str] = set()
    for index, scene in enumerate(scenes):
        scene["text"] = _sanitize_animated_text(scene.get("text", ""))
        widget = _motion_widget(scene.get("widget_type") or scene.get("widget"), index)
        if widget in used:
            widget = next(
                (
                    candidate
                    for candidate in _MOTION_WIDGET_ORDER
                    if candidate not in used
                ),
                _MOTION_WIDGET_ORDER[index % len(_MOTION_WIDGET_ORDER)],
            )
        used.add(widget)
        scene["widget_type"] = widget

        from_default, to_default, label_default = _MOTION_METRIC_DEFAULTS.get(
            widget, ("", "", "")
        )
        scene["metric_from"] = str(scene.get("metric_from") or from_default or "").strip()
        scene["metric_to"] = str(
            scene.get("metric_to") or to_default or scene["metric_from"] or ""
        ).strip()
        scene["metric_from"], scene["metric_to"] = _grounded_metric_pair(
            scene["metric_from"], scene["metric_to"], from_default, to_default
        )
        # Spoken-number lock: on-screen metric must match narration.
        _lock_scene_metrics(scene)
        scene["metric_label"] = str(
            scene.get("metric_label") or label_default or ""
        ).strip()

        step_label = " ".join(str(scene.get("step_label") or "").split())
        scene["step_label"] = step_label[:80] or _MOTION_STEP_DEFAULTS.get(widget, "एक नई सोच")

        steps = _as_list(scene.get("steps"), 3)
        if widget == "steps":
            fallback_steps = ["ध्यान खींचो", "भरोसा बनाओ", "यादगार मोड़ दो"]
            while len(steps) < 3:
                steps.append(fallback_steps[len(steps) % len(fallback_steps)])
        scene["steps"] = steps[:3]

        highlights = _as_list(scene.get("highlight_words"), 3)
        scene["highlight_words"] = list(dict.fromkeys(highlights))[:3]

        badge = " ".join(str(scene.get("badge") or "").split()).upper()
        scene["badge"] = badge[:32] or _MOTION_BADGES.get(widget, "KLIPR")

        cue = str(scene.get("sfx_cue") or scene.get("sfx") or "").strip().lower()
        scene["sfx_cue"] = cue if cue in _MOTION_SFX_VALID else _MOTION_SFX.get(widget, "pop")
    return scenes


def _motion_caption_highlights(scene: dict[str, Any], limit: int = 2) -> list[str]:
    tokens = re.findall(r"[A-Za-z0-9\u0900-\u097F]+", str(scene.get("caption") or ""))
    ranked = sorted({token for token in tokens if len(token) >= 4}, key=lambda w: -len(w))
    return ranked[:limit]


def motion_fallback_package(idea: dict[str, Any]) -> dict[str, Any]:
    """Disabled: V2 rendering requires an approved, grounded script."""
    raise RuntimeError(
        "Motion fallback scripts are disabled in V2; approved script required"
    )


def _pick_fallback_theme(idea: dict[str, Any]) -> dict[str, Any]:
    """Match the idea to a fully written Hindi story theme (never raw titles)."""
    text = " ".join(
        str(idea.get(key) or "") for key in ("title", "transcript", "description", "summary")
    ).lower()
    for theme in _FALLBACK_THEMES:
        triggers = theme.get("triggers") or ()
        if any(trigger in text for trigger in triggers):
            return theme
    return _FALLBACK_THEMES[-1]


def fallback_package(idea: dict[str, Any]) -> dict[str, Any]:
    """Zero-cost Hindi story writer used when no LLM is configured.

    Every theme is a complete four-act Hindi mystery written only in natural
    Devanagari, with a distinct English visual keyword per scene. The source
    title is never injected mid-sentence, so the spoken script can never turn
    into "Hindi template + raw English news headline".
    """
    theme = _pick_fallback_theme(idea)
    beats = list(theme["beats"])
    keywords = list(theme["keywords"])

    scenes: list[dict[str, str]] = [
        {"text": text, "keywords": keyword, "image_prompt": _story_image(keyword)}
        for text, keyword in zip(beats[:6], keywords[:6])
    ]
    scenes = fit_word_budget(scenes[:6])
    scenes = _apply_captions(scenes)

    script = " ".join(scene["text"] for scene in scenes)
    topic = _title_case_topic(idea.get("title", ""))
    if _DEVANAGARI_RE.search(topic) and len(topic) <= 70:
        display_title = topic
    else:
        display_title = theme["title"]

    ascii_words = [w for w in re.findall(r"[A-Za-z]{4,}", " ".join(keywords))][:6]
    tags = list(
        dict.fromkeys(ascii_words + ["hindi", "story", "shorts", "mystery", "viral"])
    )
    return {
        "title": truncate(f"{display_title} #Shorts", 92),
        "description": truncate(
            f"{display_title} की वो कहानी जिसका जवाब आज तक नहीं मिला। "
            "#Shorts #Hindi #Mystery",
            290,
        ),
        "tags": tags[:12],
        "scenes": scenes,
        "script": script,
        "fallback": True,
    }


def _normalize(
    data: dict[str, Any],
    idea: dict[str, Any],
    fillers: tuple[str, ...] | list[str] | None = None,
    low: int = 70,
    high: int = 90,
    min_scenes: int = 6,
    max_scenes: int = 6,
) -> dict[str, Any]:
    scenes_raw = data.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        # Accept a plain script string as a last resort.
        pieces = _sentences(str(data.get("script", "")))
        scenes_raw = [
            {"text": p, "keywords": " ".join(_sentences(idea.get("title", "")))}
            for p in pieces
        ]

    scenes: list[dict[str, Any]] = []
    for scene in scenes_raw[:max_scenes]:
        caption = ""
        speaker = ""
        emotion = ""
        gesture = ""
        character = ""
        visual_prompt = ""
        sfx = ""
        camera_motion = ""
        mood_light = ""
        motion: dict[str, Any] = {}
        if isinstance(scene, str):
            text, keywords, image_prompt = scene, "", ""
        elif isinstance(scene, dict):
            text = str(scene.get("text") or scene.get("line") or "").strip()
            caption = str(
                scene.get("caption") or scene.get("subtitle") or scene.get("screen_text") or ""
            ).strip()
            keywords = str(scene.get("keywords") or scene.get("keyword") or "").strip()
            image_prompt = str(
                scene.get("visual_prompt")
                or scene.get("image_prompt")
                or scene.get("image")
                or ""
            ).strip()
            visual_prompt = image_prompt
            speaker = str(
                scene.get("speaker") or scene.get("voice") or scene.get("role") or ""
            ).strip().lower()
            emotion = str(scene.get("emotion") or scene.get("mood") or "").strip().lower()
            gesture = str(scene.get("gesture") or scene.get("action") or "").strip().lower()
            character = str(scene.get("character") or scene.get("template") or "").strip().lower()
            sfx = str(scene.get("sfx") or "").strip().lower()
            camera_motion = str(scene.get("camera_motion") or "").strip().lower()
            mood_light = str(scene.get("mood_light") or "").strip().lower()
            motion = {
                "widget_type": scene.get("widget_type") or scene.get("widget") or "",
                "metric_from": scene.get("metric_from") or "",
                "metric_to": scene.get("metric_to") or "",
                "metric_label": scene.get("metric_label") or "",
                "step_label": scene.get("step_label") or "",
                "steps": scene.get("steps"),
                "highlight_words": scene.get("highlight_words"),
                "sfx_cue": scene.get("sfx_cue") or scene.get("sfx") or "",
                "badge": scene.get("badge") or "",
                "stage": scene.get("stage") or "",
                "cast": scene.get("cast"),
                "prop": scene.get("prop") or "",
                "defeated": scene.get("defeated"),
            }
        else:
            continue
        text = re.sub(r"^[\-\*\d.\s]+", "", " ".join(text.split()))
        if len(text.split()) < 3:
            continue
        if not keywords and not image_prompt:
            keywords = "dark cinematic scene"
        entry = {
            "text": text,
            "caption": _clean_caption(caption, text),
            "keywords": keywords or "dark cinematic scene",
            "image_prompt": image_prompt or _story_image(keywords),
            "visual_prompt": visual_prompt or image_prompt or _story_image(keywords),
        }
        if speaker:
            entry["speaker"] = speaker
        if emotion:
            entry["emotion"] = emotion
        if gesture:
            entry["gesture"] = gesture
        if character:
            entry["character"] = character
        if sfx:
            entry["sfx"] = sfx
        if camera_motion:
            entry["camera_motion"] = camera_motion
        if mood_light:
            entry["mood_light"] = mood_light
        if any(str(value or "").strip() for key, value in motion.items() if key != "steps"):
            entry.update(motion)
        elif motion.get("steps"):
            entry.update(motion)
        scenes.append(entry)

    if not scenes:
        return fallback_package(idea)

    title = " ".join(str(data.get("title") or idea.get("title") or "Viral Short").split())
    title = re.sub(r"#shorts?", "", title, flags=re.I).strip(" -–—|")
    title = truncate(f"{title} #Shorts", 95)

    tags_raw = data.get("tags") or []
    if isinstance(tags_raw, str):
        tags_raw = tags_raw.split(",")
    tags = []
    for tag in tags_raw:
        clean = re.sub(r"[^a-zA-Z0-9 ]", "", str(tag)).strip().lower()
        if clean and clean not in tags:
            tags.append(clean[:30])
    if not tags:
        tags = ["shorts", "viral", "trending"]
    tags = tags[:12]

    description = " ".join(str(data.get("description") or "").split())
    if "#shorts" not in description.lower():
        description = f"{description} #Shorts #Viral #Trending".strip()
    description = truncate(description, 300)

    scenes = fit_word_budget(
        scenes,
        low=low,
        high=high,
        min_scenes=min_scenes,
        max_scenes=max_scenes,
        fillers=fillers,
    )
    scenes = _apply_captions(scenes)
    character_sheet = str(data.get("character_sheet") or "").strip()
    for scene in scenes:
        scene.setdefault("character_sheet", character_sheet)
        if not scene.get("visual_prompt"):
            scene["visual_prompt"] = scene.get("image_prompt") or _story_image(
                scene.get("keywords", "")
            )
    script = " ".join(scene["text"] for scene in scenes)
    return {
        "title": title,
        "description": description,
        "tags": tags,
        "scenes": scenes,
        "script": script,
        "character_sheet": character_sheet,
        "angle": str(data.get("angle") or data.get("style") or "").strip(),
        "fallback": False,
    }


def _format_hooks(context: dict[str, Any] | None) -> str:
    hooks = (context or {}).get("winning_hooks") or []
    if not hooks:
        return "(none yet — set the pattern)"
    return "\n".join(f"- {truncate(str(hook), 160)}" for hook in hooks[:5])


def _format_topics(context: dict[str, Any] | None) -> str:
    topics = (context or {}).get("avoid_topics") or []
    if not topics:
        return "(none — this is a fresh angle)"
    return "\n".join(f"- {truncate(str(topic), 120)}" for topic in topics[:8])


_LOW_MEMORY_SCENE_MIN = 7
_LOW_MEMORY_SCENE_MAX = 8
# Edge-TTS speaks Hindi at roughly 1.75 words/second on the free tier: 62–72
# words land at 35–42 s, which is 630–756 frames at the 18 fps capture rate.
_LOW_MEMORY_ANIMATED_WORDS = (62, 72)
_LOW_MEMORY_MOTION_WORDS = (62, 72)


def _low_memory_pacing_note(
    config: Config,
    min_words: int,
    max_words: int,
    *,
    motion: bool = False,
    qa: bool = False,
) -> str:
    """Pacing override for the 512MB cloud renderer (18 fps capture)."""
    if not getattr(config, "low_memory_mode", False):
        return ""
    if motion:
        card_note = (
            " Keep the six widget types in order, spread across seven or eight "
            "cards by adding one recap card before the final tip (and one optional "
            "payoff card if needed); never exceed eight scenes."
        )
    else:
        card_note = ""
    if qa:
        directive = (
            f"Treat a {_LOW_MEMORY_SCENE_MIN}–{_LOW_MEMORY_SCENE_MAX} scene script "
            "with this word count as CORRECT pacing; do not penalise it for being "
            "shorter than the standard scene count."
        )
    else:
        directive = (
            f"Write exactly {_LOW_MEMORY_SCENE_MIN} or {_LOW_MEMORY_SCENE_MAX} "
            "scenes, about 8–10 spoken words each. Do not write 10–12 scenes "
            "and do not drag the ending."
        )
    return (
        "\n\nCLOUD LOW-MEMORY PACING (overrides earlier scene counts and durations): "
        f"Target 35–42 seconds and {min_words}–{max_words} spoken Hindi words. "
        "The renderer captures at 18 fps, so this is roughly 650–750 frames. "
        f"{directive}{card_note} Keep every caption identical to its spoken text, "
        "all spoken and displayed numbers consistent, and all dialogue in Devanagari Hindi."
    )


def _generate_animated_package(
    idea: dict[str, Any],
    niche: str | None,
    config: Config,
    brain_context: dict[str, Any] | None,
    feedback: str = "",
) -> dict[str, Any]:
    """Write a warm Hindi moral / devotional story for the illustrated 2D katha."""
    if not llm_available(config):
        log.info("No LLM configured — using the 2D moral fallback writer")
        return animated_fallback_package(idea)

    low_memory = bool(getattr(config, "low_memory_mode", False))
    pacing_note = _low_memory_pacing_note(
        config, *_LOW_MEMORY_ANIMATED_WORDS
    )
    word_low, word_high = _LOW_MEMORY_ANIMATED_WORDS if low_memory else (80, 110)
    scene_low, scene_high = (
        (_LOW_MEMORY_SCENE_MIN, _LOW_MEMORY_SCENE_MAX) if low_memory else (10, 12)
    )
    prompt = ANIMATED_USER_PROMPT.format(
        title=idea.get("title", ""),
        niche=niche or "general",
        velocity=idea.get("velocity_multiplier", 0),
        views=int(idea.get("views") or 0),
        transcript=truncate(idea.get("transcript") or "(no transcript available)", 2600),
        winning_hooks=_format_hooks(brain_context),
        avoid_topics=_format_topics(brain_context),
    ) + pacing_note
    if feedback:
        prompt += (
            "\n\nREWRITE REQUIRED — the QA reviewer rejected the previous draft "
            f"with: {truncate(feedback, 500)}\n"
            "Keep the same idea and format, but fix exactly that problem. Return "
            "the full corrected JSON only."
        )
    try:
        raw = _chat(
            [
                {"role": "system", "content": ANIMATED_SYSTEM_PROMPT + pacing_note},
                {"role": "user", "content": prompt},
            ],
            config,
        )
        package = _normalize(
            _extract_json(raw),
            idea,
            fillers=ANIMATED_FILLERS,
            low=word_low,
            high=word_high,
            min_scenes=scene_low,
            max_scenes=scene_high,
        )
        if package.get("fallback"):
            # _normalize fell back to the cinematic mystery writer; use the
            # moral/devotional one instead so the 2D animator gets warm scenes.
            package = animated_fallback_package(idea)
        package["video_mode"] = "animated_2d"
        # Repair the known मांग / ममता slip, then rebuild captions from the
        # corrected spoken text so voice and screen stay word-for-word.
        scenes = package.get("scenes") or []
        _sanitize_animated_scenes(scenes)
        _apply_captions(scenes)
        package["scenes"] = scenes
        package["script"] = " ".join(str(scene.get("text") or "") for scene in scenes)
        if not package.get("angle"):
            package["angle"] = "2D Moral Story"
        # Guarantee the animator always has a valid, consistent character tag
        # and every beat has a speaker voice.
        scenes = package.get("scenes") or []
        character = next(
            (str(s.get("character")) for s in scenes if s.get("character")), "modern_narrator"
        )
        for position, scene in enumerate(scenes):
            scene.setdefault("character", character)
            scene.setdefault("speaker", _DEFAULT_SPEAKER_CYCLE[position % len(_DEFAULT_SPEAKER_CYCLE)])
            scene.setdefault("emotion", ("curious", "emotional", "happy")[position % 3])
            scene.setdefault("gesture", ("hand_on_chest", "open_palms_explain", "namaste_bless")[position % 3])
        _sanitize_animated_scenes(scenes)
        if len({str(s.get("speaker")) for s in scenes}) < 2:
            # A single narrator for six beats kills the drama; force a dialogue
            # turn on the middle beats so the voice mix always switches.
            for position, scene in enumerate(scenes):
                scene["speaker"] = _DEFAULT_SPEAKER_CYCLE[position % len(_DEFAULT_SPEAKER_CYCLE)]
        # Lock one consistent visual identity for every scene. When the writer
        # omits character_sheet, reuse the matching fallback theme so the
        # illustrator still paints the story's real characters.
        character_sheet = str(package.get("character_sheet") or "").strip()
        if not character_sheet:
            theme = _pick_animated_theme(idea)
            character_sheet = str(theme.get("character_sheet") or _DEFAULT_CHARACTER_SHEET)
        package["character_sheet"] = character_sheet
        for scene in scenes:
            scene["character_sheet"] = character_sheet
            if not scene.get("visual_prompt"):
                scene["visual_prompt"] = scene.get("image_prompt") or _storybook_image(
                    scene.get("keywords", "")
                )
            # Keep only a valid writer-supplied cue; the sequence pass below
            # infers the rest from each beat's Hindi action text and thins
            # back-to-back duplicates.
            if str(scene.get("sfx") or "").strip().lower() not in _ANIMATED_SFX_VALID:
                scene.pop("sfx", None)
        _animated_sfx_sequence(scenes)
        _apply_animated_motion(scenes)
        apply_craft_fields(scenes)
        log.info(
            "2D story ready (%s scenes, %s words, character=%s, speakers=%s, sfx=%s)",
            len(scenes),
            len(package.get("script", "").split()),
            character,
            ", ".join(dict.fromkeys(str(s.get("speaker")) for s in scenes)),
            ", ".join(str(s.get("sfx")) for s in scenes),
        )
        return package
    except Exception as exc:
        log.warning("2D LLM generation failed (%s) — using fallback writer", exc)
        fallback = animated_fallback_package(idea)
        fallback["fallback_reason"] = str(exc)
        return fallback


MOTION_FILLERS = (
    "यही छोटा बदलाव धीरे-धीरे पूरी तस्वीर बदल देता है।",
    "साफ सोच हमेशा तेज़ काम की सबसे बड़ी वजह बनती है।",
    "जब तरीका आसान हो, तो नतीजा खुद बोलने लगता है।",
    "रोज़ की एक छोटी आदत बड़ा फर्क बनाती है।",
    "इसीलिए आज से एक कदम पहले उठाना सबसे ज़रूरी है।",
    "सही शुरुआत वही है जो अंत तक चलती रहे।",
)


def _generate_motion_package(
    idea: dict[str, Any],
    niche: str | None,
    config: Config,
    brain_context: dict[str, Any] | None,
    feedback: str = "",
) -> dict[str, Any]:
    """Write a clean Hindi card-based explainer for the motion-graphics format."""
    if not llm_available(config):
        log.info("No LLM configured — using the motion-graphics fallback writer")
        return motion_fallback_package(idea)

    low_memory = bool(getattr(config, "low_memory_mode", False))
    pacing_note = _low_memory_pacing_note(
        config, *_LOW_MEMORY_MOTION_WORDS, motion=True
    )
    word_low, word_high = _LOW_MEMORY_MOTION_WORDS if low_memory else (70, 90)
    scene_low, scene_high = (
        (_LOW_MEMORY_SCENE_MIN, _LOW_MEMORY_SCENE_MAX) if low_memory else (6, 6)
    )
    prompt = MOTION_USER_PROMPT.format(
        title=idea.get("title", ""),
        niche=niche or "general",
        velocity=idea.get("velocity_multiplier", 0),
        views=int(idea.get("views") or 0),
        transcript=truncate(idea.get("transcript") or "(no transcript available)", 2600),
        winning_hooks=_format_hooks(brain_context),
        avoid_topics=_format_topics(brain_context),
    ) + pacing_note
    if feedback:
        prompt += (
            "\n\nREWRITE REQUIRED — the QA reviewer rejected the previous draft "
            f"with: {truncate(feedback, 500)}\n"
            "Keep the same idea and format, but fix exactly that problem. Return "
            "the full corrected JSON only."
        )
    try:
        raw = _chat(
            [
                {"role": "system", "content": MOTION_SYSTEM_PROMPT + pacing_note},
                {"role": "user", "content": prompt},
            ],
            config,
        )
        package = _normalize(
            _extract_json(raw), idea, fillers=MOTION_FILLERS,
            low=word_low, high=word_high,
            min_scenes=scene_low, max_scenes=scene_high,
        )
        if package.get("fallback"):
            package = motion_fallback_package(idea)
        package["video_mode"] = "motion_graphics"
        scenes = package.get("scenes") or []
        _sanitize_motion_scenes(scenes)
        _apply_captions(scenes)
        for scene in scenes:
            if not scene.get("highlight_words"):
                scene["highlight_words"] = _motion_caption_highlights(scene)
        package["scenes"] = scenes
        package["script"] = " ".join(str(scene.get("text") or "") for scene in scenes)
        if not package.get("angle"):
            package["angle"] = "Motion Graphics Explainer"
        log.info(
            "Motion explainer ready (%s scenes, %s words, widgets=%s)",
            len(scenes),
            len(package.get("script", "").split()),
            ", ".join(str(scene.get("widget_type")) for scene in scenes),
        )
        return package
    except Exception as exc:
        log.warning("Motion LLM generation failed (%s) — using fallback writer", exc)
        fallback = motion_fallback_package(idea)
        fallback["fallback_reason"] = str(exc)
        return fallback


def generate_package(
    idea: dict[str, Any],
    niche: str | None = None,
    config: Config = CFG,
    brain_context: dict[str, Any] | None = None,
    video_mode: str | None = None,
    feedback: str = "",
) -> dict[str, Any]:
    """Produce {title, description, tags, scenes, script} for one viral idea.

    ``feedback`` is the QA reviewer's rejection reason. When set, the writer is
    asked to keep the idea but fix that exact flaw, so the producer can repair a
    weak script *before* paying for TTS and a full frame render.
    """
    mode = config.resolve_video_mode(video_mode or str(idea.get("video_mode") or ""))
    if mode == "animated_2d":
        return _generate_animated_package(idea, niche, config, brain_context, feedback)
    if mode == "motion_graphics":
        return _generate_motion_package(idea, niche, config, brain_context, feedback)

    angle = choose_style(idea, niche)
    if not llm_available(config):
        log.info("No LLM configured — using transcript fallback writer")
        package = fallback_package(idea)
        package["angle"] = angle["name"]
        package["video_mode"] = "cinematic"
        return package

    prompt = USER_PROMPT.format(
        title=idea.get("title", ""),
        niche=niche or "general",
        velocity=idea.get("velocity_multiplier", 0),
        views=int(idea.get("views") or 0),
        transcript=truncate(idea.get("transcript") or "(no transcript available)", 2600),
        winning_hooks=_format_hooks(brain_context),
        avoid_topics=_format_topics(brain_context),
        angle_name=angle["name"],
        angle_direction=angle["direction"],
    )
    system_prompt = f"{SYSTEM_PROMPT}\n\nSTORY STYLE LOCKED FOR THIS VIDEO: {angle['name']}"
    if feedback:
        prompt += (
            "\n\nREWRITE REQUIRED — the QA reviewer rejected the previous draft "
            f"with: {truncate(feedback, 500)}\n"
            "Keep the same idea and format, but fix exactly that problem. Return "
            "the full corrected JSON only."
        )
    try:
        raw = _chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            config,
        )
        package = _normalize(_extract_json(raw), idea)
        if not package.get("angle"):
            package["angle"] = angle["name"]
        package["video_mode"] = "cinematic"
        log.info(
            "LLM story ready (%s style, %s scenes, %s words)",
            angle["name"],
            len(package["scenes"]),
            len(package["script"].split()),
        )
        return package
    except Exception as exc:
        log.warning("LLM generation failed (%s) — using fallback writer", exc)
        fallback = fallback_package(idea)
        fallback["angle"] = angle["name"]
        fallback["video_mode"] = "cinematic"
        fallback["fallback_reason"] = str(exc)
        return fallback


def heuristic_quality(
    hook: str,
    script: str,
    video_mode: str = "cinematic",
    config: Config = CFG,
) -> dict[str, Any]:
    """Deterministic QA score used when no LLM is available or it fails."""
    animated = video_mode == "animated_2d"
    motion = video_mode == "motion_graphics"
    low_memory = bool(getattr(config, "low_memory_mode", False))
    hook = " ".join((hook or "").split())
    script = " ".join((script or "").split())
    hook_words = hook.split()
    words = script.split()
    sentences = [s for s in _sentences(script)]
    avg_sentence = len(words) / max(1, len(sentences))

    score = 47 if motion else 45 if animated else 50
    hook_strength = 32 if motion else 30 if animated else 35
    reasons: list[str] = []

    if 3 <= len(hook_words) <= (18 if motion else 20 if animated else 16):
        score += 14 if (animated or motion) else 16
        hook_strength += 30
    elif len(hook_words) <= (22 if motion else 24 if animated else 22):
        score += 8
        hook_strength += 15
    else:
        reasons.append("hook is long")

    if motion:
        # Motion explainers need a clear, useful promise — not mystery or drama.
        promise = re.search(
            r"\b(how|why|stop|start|grow|faster|simple|easy|secret|today|step|method|"
            r"save|double|triple|fix|build|learn)\b"
            r"|कैसे|क्यों|आसान|तेज़|तेज|सीख|तरीका|तरीक़ा|राज|सच|आज|कदम|मदद|"
            r"बदलाव|शुरुआत|फायदा|सोच|कोशिश|समय",
            hook.lower(),
        )
        if promise:
            score += 12
            hook_strength += 20
        else:
            score -= 6
            reasons.append("hook lacks a clear useful promise")
    elif animated:
        # 2D stories are judged on emotional pull, not mystery/crime curiosity.
        warmth = re.search(
            r"दिल|प्यार|प्रेम|माँ|मां|कृष्ण|कन्हैया|मुस्कुर|खुशी|उम्मीद|आँसू|आंसू|"
            r"शांति|भरोसा|अपनापन|रिश्ता|दया|कृपा|भक्ति|सीख|कहानी|बच्चा|लड़का|"
            r"गुरु|ऋषि|किसान|याद|धन्यवाद|अकबर|बीरबल|दरबार|राजा|रानी|मंत्री|"
            r"न्याय|बुद्धि|चतुर|अक्ल|सूझ|ज्ञान|विवेक|मित्र|चोर|सिंह|चूहा|कौआ|"
            r"खरगोश|पंचतंत्र|"
            r"\b(dil|pyaar|maa|krishna|khushi|ummeed|shanti|bharosa|kahani|seekh|"
            r"akbar|birbal|court|wise|clever|moral)\b",
            hook.lower(),
        )
        if warmth:
            score += 12
            hook_strength += 20
        else:
            score -= 6
            reasons.append("hook lacks emotional pull")
    else:
        curiosity = re.search(
            r"\b(nobody|never|nothing|still|strange|missing|vanished|disappeared|"
            r"impossible|empty|locked|found|last|inside|secret|wrong|truth|warning|"
            r"actually|really|stopped|deleted|recorded|case|unsolved|unknown|"
            r"didn't|wasn't|doesn't|isn't|couldn't|wouldn't)\b"
            r"|रहस्य|गायब|खतरा|क्यों|कभी नहीं|अजीब|सच|आखिरी|बंद|मिला|डर|चीख|"
            r"रात|नाम|सवाल|जवाब|छिपा|अनसुलझा|शरीर|साया|आवाज़|दरवाज़ा|कमरा|"
            r"रिपोर्ट|पुलिस|जांच|सबूत|तस्वीर|फाइल|लाश|खून|अंधेरा|भूत|श्राप",
            hook.lower(),
        )
        if curiosity:
            score += 10
            hook_strength += 20
    if re.search(r"\d|\?|%|\$", hook):
        score += 5
        hook_strength += 10

    if motion:
        # Motion explainers: 70–90 words normally, 62–72 on the cloud renderer.
        word_low, word_high = _LOW_MEMORY_MOTION_WORDS if low_memory else (70, 90)
        if word_low <= len(words) <= word_high:
            score += 16
        elif word_low - 10 <= len(words) <= word_high + 10:
            score += 8
            reasons.append(
                f"script length is slightly outside the {word_low}–{word_high} target"
            )
        else:
            score -= 12
            reasons.append("script length is off-target")

        action = re.search(
            r"तरीका|कदम|शुरू|करो|करें|आज|रोज़|रोज|सीख|मदद|बदलाव|आसान|तेज़|तेज|"
            r"फायदा|कोशिश|सोच|समय|भरोसा|ध्यान|याद",
            script,
        )
        if action:
            score += 10
        else:
            score -= 6
            reasons.append("the next step is not clear")

        if re.search(r"\d|%|K\b|M\b", script):
            score += 5
    elif animated:
        # 2D target: 95–115 words normally, 62–72 on the cloud renderer.
        word_low, word_high = _LOW_MEMORY_ANIMATED_WORDS if low_memory else (95, 115)
        if word_low <= len(words) <= word_high:
            score += 16
        elif word_low - 10 <= len(words) <= word_high + 10:
            score += 8
            reasons.append(
                f"script length is slightly outside the {word_low}–{word_high} target"
            )
        else:
            score -= 12
            reasons.append("script length is off-target")

        moral = re.findall(
            r"सीख|पाठ|मतलब|समझ|सच्च|दिल से|अच्छाई|मदद|प्रेम|भरोसा|शांति|दया|कृपा|"
            r"भक्ति|मूल्य|धन्य|आशीर्वाद|कृष्ण|न्याय|बुद्धि|चतुर|अक्ल|सूझ|उपाय|हल|"
            r"ज्ञान|विवेक|मित्रता|ईमानदार|सच्चाई|पंचतंत्र|अकबर|बीरबल|समझदार",
            script,
        )
        if moral:
            score += 10
        else:
            score -= 6
            reasons.append("moral/devotional lesson is not clear")

        # One consistent character/relationship should anchor every scene.
        anchors = re.findall(
            r"कृष्ण|कन्हैया|राधा|गुरु|ऋषि|साधु|शिष्य|माँ|मां|बेटा|बेटी|पिता|"
            r"किसान|लड़का|लड़की|भक्त|बच्चा|अकबर|बीरबल|राजा|रानी|मंत्री|चोर|"
            r"सिंह|चूहा|कौआ|खरगोश|बंदर|कछुआ|हाथी",
            script,
        )
        if len(anchors) >= 2:
            score += 5
    else:
        if 70 <= len(words) <= 90:
            score += 15
        elif 55 <= len(words) <= 105:
            score += 8
        else:
            reasons.append("script length is off-target")

    if avg_sentence <= 13:
        score += 7
    if len(sentences) >= 4:
        score += 4
    devanagari = len(re.findall(r"[\u0900-\u097F]", script))
    if devanagari >= 40:
        score += 5
    elif devanagari == 0:
        reasons.append("script is not in Hindi")
    if not reasons:
        if motion:
            reasons.append(
                "clear number-led hook and tight 35–42 s explainer pacing"
                if low_memory
                else "clear number-led hook and tight 32–38 s explainer pacing"
            )
        else:
            reasons.append(
                "warm Hindi hook, clear moral and tight 35–42 s pacing"
                if low_memory
                else "warm Hindi hook, clear moral and full 40–46 s pacing"
                if animated
                else "clear Hindi hook and tight pacing"
            )

    score = int(clamp(score, 0, 100))
    hook_strength = int(clamp(hook_strength, 0, 100))
    return {
        "score": score,
        "hook_strength": hook_strength,
        "reason": "; ".join(reasons),
        "source": "heuristic",
    }


def score_quality(
    title: str,
    script: str,
    niche: str | None = None,
    config: Config = CFG,
    video_mode: str = "cinematic",
) -> dict[str, Any]:
    """LLM hook/script review; unavailable review fails closed."""
    animated = video_mode == "animated_2d"
    motion = video_mode == "motion_graphics"
    hook = next(
        (s.strip() for s in re.split(r"(?<=[.!?।])\s+", script or "") if s.strip()), ""
    )
    if not llm_available(config):
        return _v2_qa_pending()

    if motion:
        template = MOTION_QUALITY_PROMPT
    elif animated:
        template = ANIMATED_QUALITY_PROMPT
    else:
        template = QUALITY_PROMPT
    prompt = template.format(
        title=title,
        niche=niche or "general",
        hook=truncate(hook, 240),
        script=truncate(script, 2600),
    )
    if getattr(config, "low_memory_mode", False) and (animated or motion):
        word_low, word_high = (
            _LOW_MEMORY_ANIMATED_WORDS if animated else _LOW_MEMORY_MOTION_WORDS
        )
        prompt += _low_memory_pacing_note(
            config, word_low, word_high, motion=motion, qa=True
        )
    try:
        raw = _chat(
            [
                {"role": "system", "content": "You are a strict short-form video QA reviewer."},
                {"role": "user", "content": prompt},
            ],
            config,
            temperature=0.15,
            max_tokens=900,
            json_mode=True,
        )
        data = _extract_json(raw)
        score = int(clamp(int(float(data.get("score", 0))), 0, 100))
        hook_strength = int(clamp(int(float(data.get("hook_strength", 0))), 0, 100))
        result = {
            "score": score,
            "hook_strength": hook_strength,
            "reason": truncate(str(data.get("reason") or "LLM QA review"), 280),
            "source": "llm",
        }
        log.info("QA LLM score %s/100 (%s)", score, result["reason"])
        return result
    except Exception as exc:
        log.warning("LLM QA unavailable (%s)", type(exc).__name__)
        return _v2_qa_pending()


# ---------------------------------------------------------------------------
# V2 cinematic story writer + strict independent QA
#
# V2 never uses a template writer and never uses the legacy heuristic scorer.
# The writer is Gemini 3.5 Flash-Lite (native JSON endpoint) with a single,
# explicitly approved Groq fallback. The reviewer is a *separate* Groq model
# (with a Cloudflare backup only on 429/503), serialized through one global
# lock so no two Groq calls are ever in flight at the same time.
# ---------------------------------------------------------------------------

_GROQ_LOCK = threading.RLock()  # reentrant: header recording runs inside the chat lock
_V2_GROQ_LOCK = _GROQ_LOCK  # explicit alias for callers inspecting the gate
_V2_GROQ_MAX_RETRIES = 2  # initial attempt + 2 retries
_V2_RETRYABLE_STATUSES = (429, 500, 502, 503, 504)
_MAX_RETRY_AFTER_SECONDS = 60.0  # cap pathological Retry-After; then use backup
_LAST_GROQ_HEADERS: dict[str, str] = {}


class _GroqUnavailable(RuntimeError):
    """Groq is rate-limited/unavailable and the approved backup may be used."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def last_groq_headers() -> dict[str, str]:
    """Snapshot of rate-limit headers from the latest Groq V2 response."""
    with _GROQ_LOCK:
        return dict(_LAST_GROQ_HEADERS)


def _record_groq_response(response: Any) -> None:
    """Capture Groq rate-limit headers (never credentials) for the usage ledger."""
    headers = groq_rate_headers(response)
    if not headers:
        return
    status = _v2_status(response)
    with _GROQ_LOCK:
        _LAST_GROQ_HEADERS.clear()
        _LAST_GROQ_HEADERS.update(headers)
    log.info("V2_QUOTA groq_status=%s %s", status, " ".join(f"{k}={v}" for k, v in headers.items()))
    if status == 429:
        log.warning("V2 Groq 429 rate-limited; honouring Retry-After before backup fallback")


def _v2_status(response: Any) -> int:
    try:
        return int(getattr(response, "status_code", 200) or 200)
    except (TypeError, ValueError):
        return 200


def _v2_retry_delay(response: Any, attempt: int) -> float:
    """Honour Retry-After (capped at 60s); fall back to short backoff (3s, 8s)."""
    raw = retry_after_seconds(response)
    if raw is not None:
        if raw <= _MAX_RETRY_AFTER_SECONDS:
            return raw
        log.warning("V2 Retry-After=%.0fs capped at %.0fs before backup fallback", raw, _MAX_RETRY_AFTER_SECONDS)
        return _MAX_RETRY_AFTER_SECONDS
    return 3.0 if attempt <= 0 else 8.0


def _v2_response_text(data: Any, provider: str) -> str:
    """Pull the model's text out of Gemini / OpenAI / Cloudflare JSON bodies."""
    if not isinstance(data, dict):
        raise ValueError("V2 reviewer returned a non-object response")
    if provider == "gemini":
        candidates = data.get("candidates") or []
        if candidates and isinstance(candidates[0], dict):
            content = candidates[0].get("content") or {}
            parts = content.get("parts") or [] if isinstance(content, dict) else []
            text = "".join(
                str(part.get("text") or "")
                for part in parts
                if isinstance(part, dict)
            ).strip()
            if text:
                return text
    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        if isinstance(message, dict):
            texts: list[str] = []
            for key in ("content", "reasoning_content", "reasoning"):
                text = message.get(key)
                if isinstance(text, str) and text.strip():
                    texts.append(text.strip())
            for text in texts:
                if "{" in text:
                    return text
            if texts:
                return texts[0]
    result = data.get("result")
    if isinstance(result, dict):
        text = result.get("response") or result.get("content")
        if isinstance(text, str) and text.strip():
            return text.strip()
        inner = result.get("choices") or []
        if inner and isinstance(inner[0], dict):
            message = inner[0].get("message") or {}
            text = message.get("content") if isinstance(message, dict) else None
            if isinstance(text, str) and text.strip():
                return text.strip()
    text = data.get("response")
    if isinstance(text, str) and text.strip():
        return text.strip()
    raise ValueError(f"V2 {provider} response contained no text")


def _gemini_native_json(
    system_instruction: str,
    user_prompt: str,
    config: Config = CFG,
    *,
    max_attempts: int = 3,
) -> dict[str, Any]:
    """Gemini 3.5 Flash-Lite native generateContent call, strict JSON output.

    The body deliberately omits every sampling parameter (temperature, top_p,
    top_k, frequency_penalty, presence_penalty). Flash-Lite 3.5 only accepts a
    ``minimal`` thinking level and JSON is enforced by responseMimeType.
    ``contents`` is a single user turn, so a model turn can never trail it.
    """
    key = _clean_value(getattr(config, "gemini_api_key", ""))
    if not key:
        raise RuntimeError("Gemini API key is not configured")
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}
    payload: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": str(system_instruction)}]},
        "contents": [{"role": "user", "parts": [{"text": str(user_prompt)}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinking_level": "minimal"},
        },
    }
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        response = requests.post(
            V2_GEMINI_URL, headers=headers, json=payload, timeout=config.llm_timeout
        )
        status = _v2_status(response)
        if status in _V2_RETRYABLE_STATUSES and attempt < attempts - 1:
            time.sleep(_v2_retry_delay(response, attempt))
            continue
        if status >= 400:
            raise RuntimeError(f"Gemini V2 writer returned HTTP {status}")
        try:
            return _extract_json(_v2_response_text(response.json(), "gemini"))
        except ValueError:
            if attempt < attempts - 1:
                continue
            raise
    raise RuntimeError("Gemini V2 writer did not return a result")


def _groq_v2_chat(
    messages: list[dict[str, str]],
    config: Config = CFG,
    model: str = V2_REVIEWER_MODEL,
    temperature: float = 0.2,
    max_tokens: int = 1600,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One approved Groq model only, serialized by a process-wide lock.

    Retries are capped at two and Retry-After is honoured. A 429/503 that
    survives the retries raises ``_GroqUnavailable`` so the QA caller may use
    the Cloudflare backup; every other error is a hard error.
    """
    key = _clean_value(getattr(config, "groq_api_key", ""))
    if not key:
        raise RuntimeError("Groq API key is not configured")
    url = f"{normalize_base_url(GROQ_BASE)}/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    if schema is not None:
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "v2_quality", "strict": True, "schema": schema}}
    with _GROQ_LOCK:
        for attempt in range(_V2_GROQ_MAX_RETRIES + 1):
            try:
                response = requests.post(
                    url, headers=headers, json=payload, timeout=config.llm_timeout
                )
            except requests.RequestException as exc:
                _record_groq_response(getattr(exc, "response", None))
                if attempt < _V2_GROQ_MAX_RETRIES:
                    time.sleep(1 + attempt)
                    continue
                raise
            _record_groq_response(response)
            status = _v2_status(response)
            if status in _V2_RETRYABLE_STATUSES:
                if attempt < _V2_GROQ_MAX_RETRIES:
                    time.sleep(_v2_retry_delay(response, attempt))
                    continue
                raise _GroqUnavailable(
                    f"Groq returned HTTP {status} after {attempt + 1} attempts",
                    status=status,
                )
            if status == 400 and "response_format" in payload:
                payload = dict(payload)
                payload.pop("response_format", None)
                continue
            if status >= 400:
                raise RuntimeError(f"Groq returned HTTP {status}")
            try:
                return _extract_json(_v2_response_text(response.json(), "groq"))
            except ValueError:
                # gpt-oss occasionally wraps the JSON in reasoning prose. One
                # unformatted retry is the only parse repair we allow.
                if "response_format" not in payload:
                    raise
                payload = dict(payload)
                payload.pop("response_format", None)
                continue
    raise RuntimeError("Groq V2 call did not return a result")


def _cloudflare_v2_chat(
    messages: list[dict[str, str]], config: Config = CFG
) -> dict[str, Any]:
    """Cloudflare Qwen QA backup. Called only after a Groq 429/503."""
    account = _clean_value(getattr(config, "cf_account_id", ""))
    token = _clean_value(getattr(config, "cf_api_token", ""))
    if not account or not token:
        raise RuntimeError("Cloudflare QA backup is not configured")
    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account}/ai/run/{V2_QA_BACKUP_MODEL}"
    )
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    payload: dict[str, Any] = {"messages": messages}
    response = requests.post(
        url, headers=headers, json=payload, timeout=config.llm_timeout
    )
    status = _v2_status(response)
    if status >= 400:
        raise RuntimeError(f"Cloudflare QA backup returned HTTP {status}")
    return _extract_json(_v2_response_text(response.json(), "cloudflare"))


# Optional env-gated OpenAI-compatible V2 failover providers. A missing key
# means the provider is skipped without failing the run.
V2_CEREBRAS_MODEL = "llama-3.3-70b"
V2_OPENROUTER_MODEL = "openai/gpt-oss-120b"
_V2_OPTIONAL_PROVIDERS = (
    ("cerebras", "cerebras_api_key", CEREBRAS_BASE, V2_CEREBRAS_MODEL),
    ("openrouter", "openrouter_api_key", OPENROUTER_BASE, V2_OPENROUTER_MODEL),
)


class _V2ProviderError(RuntimeError):
    """Provider failure carrying an HTTP status when one was returned."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _v2_is_failover_error(exc: Exception) -> bool:
    """True for 429/5xx, network timeouts, and empty/malformed JSON."""
    status = getattr(exc, "status", None)
    if isinstance(status, int) and (status == 429 or 500 <= status < 600):
        return True
    text = str(exc).lower()
    if re.search(r"\bhttp\s+(429|5\d{2})\b", text):
        return True
    return any(marker in text for marker in (
        "timeout", "timed out", "connection", "did not contain a json object",
        "empty json", "no json", "no text", "non-json", "no audio",
    ))


def _openai_compatible_v2_chat(
    messages: list[dict[str, str]],
    config: Config,
    *,
    base_url: str,
    api_key: str,
    model: str,
    label: str,
    temperature: float = 0.2,
    max_tokens: int = 1800,
) -> dict[str, Any]:
    """One bounded OpenAI-compatible JSON call for an optional V2 provider."""
    key = _clean_value(api_key)
    if not key:
        raise RuntimeError(f"{label} API key is not configured")
    url = f"{normalize_base_url(base_url)}/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    for attempt in range(2):
        try:
            response = requests.post(
                url, headers=headers, json=payload, timeout=config.llm_timeout
            )
        except requests.RequestException as exc:
            raise _V2ProviderError(f"{label} request failed: {exc}") from exc
        status = _v2_status(response)
        if status >= 400:
            if status == 400 and "response_format" in payload:
                payload = dict(payload)
                payload.pop("response_format", None)
                continue
            raise _V2ProviderError(f"{label} returned HTTP {status}", status=status)
        try:
            body = response.json()
        except ValueError as exc:
            raise _V2ProviderError(f"{label} returned non-JSON response") from exc
        try:
            return _extract_json(_v2_response_text(body, label))
        except ValueError as exc:
            if "response_format" in payload:
                payload = dict(payload)
                payload.pop("response_format", None)
                continue
            raise _V2ProviderError(f"{label} returned empty JSON: {exc}") from exc
    raise _V2ProviderError(f"{label} did not return a result")


def _v2_optional_provider_failover(
    messages: list[dict[str, str]], config: Config, *, max_tokens: int = 1800
) -> tuple[dict[str, Any], str, str] | None:
    """Try env-gated Cerebras then OpenRouter; return (data, model, mode) or None."""
    for label, attr, base, model in _V2_OPTIONAL_PROVIDERS:
        key = _clean_value(getattr(config, attr, ""))
        if not key:
            continue
        try:
            data = _openai_compatible_v2_chat(
                messages, config, base_url=base, api_key=key, model=model,
                label=label, max_tokens=max_tokens,
            )
            log.info("V2 failover provider succeeded: %s (%s)", label, model)
            return data, model, label
        except Exception as exc:
            log.warning("V2 failover provider %s unavailable (%s)", label, exc)
    return None


def _v2_failover_json(
    system_instruction: str,
    user_prompt: str,
    config: Config,
    *,
    max_tokens: int = 1800,
    temperature: float = 0.2,
) -> tuple[dict[str, Any], str]:
    """Gemini → Groq → optional Cerebras/OpenRouter; never crash on one limit."""
    messages = [
        {"role": "system", "content": system_instruction},
        {"role": "user", "content": user_prompt},
    ]
    failures: list[str] = []
    if _clean_value(getattr(config, "gemini_api_key", "")):
        try:
            return (
                _gemini_native_json(
                    system_instruction, user_prompt, config, max_attempts=2
                ),
                V2_WRITER_MODEL,
            )
        except Exception as exc:
            failures.append(f"Gemini: {exc}")
            log.warning("V2 Gemini call failed (%s) — trying next provider", exc)
    else:
        failures.append("Gemini unavailable (no key)")

    if _clean_value(getattr(config, "groq_api_key", "")):
        try:
            return (
                _groq_v2_chat(
                    messages, config, model=V2_REVIEWER_MODEL,
                    temperature=temperature, max_tokens=max_tokens,
                ),
                V2_REVIEWER_MODEL,
            )
        except Exception as exc:
            failures.append(f"Groq: {exc}")
            log.warning("V2 Groq call failed (%s) — trying optional failover", exc)
    else:
        failures.append("Groq unavailable (no key)")

    optional = _v2_optional_provider_failover(
        messages, config, max_tokens=max_tokens
    )
    if optional is not None:
        data, model, _mode = optional
        return data, model
    raise RuntimeError(
        "V2 writer unavailable: all configured providers failed — "
        + " | ".join(failures)
    )


V2_WRITER_SYSTEM_PROMPT = """You are the V2 cinematic-story writer for Klipr.

Write ONE self-contained cinematic micro-story in natural, spoken bolchal North Indian Hindi, written entirely in Devanagari script. It runs 19–24 seconds when spoken: 6 shots × 8–10 words (total 48–60 spoken Devanagari words). Each shot is 1-2 short punchy lines (aim 5–9 words per line). Cut every preamble; never pad.

NON-NEGOTIABLE STORY RULES:
- AGGRESSIVE 2-SECOND HOOK (NON-NEGOTIABLE): Line 1 of shot 1 is ALWAYS 7–11 punchy spoken Hindi words stating the shocking anomaly or conflict DIRECTLY — the twist first, zero location preamble, zero "ek aisa anokha ilaka hai", zero warm-up, zero vague philosophical or rhetorical questions, no "क्या आप जानते हैं", "दोस्तों", "क्या खाली जगह की कोई कीमत होती है" or "इस वीडियो में". Generic cadence only (NOT story-specific): "Is gaanv ke kisi bhi ghar mein darwaza nahi hai!" or "4,000 saal purane is shahar mein jahaz aate the!" — jump straight to the impossible detail in Devanagari Hindi grounded in THIS story's fact packet.
- ENDING / COMMENT BAIT: after the concrete payoff, close the final shot on a crisp verified payoff/consequence line. A short natural topic-specific CTA question is allowed when it fits (including "हाँ या ना?" / "सच या झूठ?"), but never force a robotic quiz on factual heritage/history stories and never end on a vague unanswered question.
- HOOK HEADLINE BADGE: provide "hook_headline" with 3–5 bold Devanagari words for Frame 0 (e.g. "बिन दरवाज़े का गाँव!") separate from captions, grounded STRICTLY in the approved fact packet (no invented claims or unsupported numbers).
- Drop a fresh visual clue every 2–4 seconds. Move in a straight line: concrete problem → discovery → memorable payoff. The final 3 seconds must deliver a concrete surprise/payoff that answers the opening contradiction; never end on a flat textbook summary.
- If the fact packet includes a surprising concrete cost/quantity (only from allowed_quantities), end on that punchline in the final shot. Never invent any number.
- Write the way people actually talk in North India (bolchal). Simple, direct, speakable Devanagari Hindi only. No romanized Hindi, no English narration, no invented idioms or gibberish.
- Preferred spoken examples (use only where natural — never force all of them): "सैटेलाइट", "टेस्ट", "सिग्नल", "लॉन्च", "दिक्कत", "पता चला".
- BANNED stiff/newsreader/cliché phrases (never use): "अंतरिक्ष के इस आधुनिक युग में", "प्रायोगिक संचार उपग्रह", "एंटेना परीक्षण", "धातु रहित", "शक्तिशाली रॉकेट द्वारा", "सफलतापूर्वक भेजा गया", "परिणामस्वरूप", "द्वारा ... किया गया", "हवाई जहाज जैसी तकनीक", "परीक्षण", "अनूठा". Use simple बोलचाल words instead (सैटेलाइट, टेस्ट, अलग/अजीब).
- Never repeat the same phrase, sentence, or inflected form of a descriptive word (such as अनोखा / अनोखे) in adjacent lines/scenes. Each line must add a new fact, action, or consequence.
- Every factual beat must cite approved claim IDs from the supplied fact packet in that scene's "claim_ids" field. Use only those IDs. Faithful spoken Hindi paraphrases of an approved claim are allowed when they preserve exact factual meaning; inventing new mechanisms, entities, quantities or causal claims is not.
- Match the exact historical era, setting, and hardware described in THIS story's fact_packet — never invent props, vehicles, or devices from other stories.
- ZERO invented numbers, percentages, multipliers, dates or quotes. Only quantities from the fact packet's allowed_quantities may appear, in digits or Hindi words. Never attribute a quote that is not in the fact packet.
- One filmable illustration prompt per shot in "visual_prompt": real people, real places, real light, one clear action matching THIS story's exact era, setting, and hardware. No charts, no graphs, no dashboards, no UI, no text, no cards, no logos, no watermarks, no captions, no infographics.
- FRAME 0 CORE ANOMALY BIAS (NON-NEGOTIABLE): Shot 1's "visual_prompt" must show THIS story's central impossible object, contradiction, or key action up close from the first frame — never a generic establishing shot, empty skyline, aerial landscape, wide empty room, or decorative scenery. Name the exact anomaly subject from the fact packet first, then the setting.
- VISUAL ANATOMY/SETTING: Complete visible human heads, faces, and natural proportions; medium/wide shots showing full head-to-shoulders clearance; NO cropped heads, NO headless figures, NO deformed hands. Match the exact historical era, setting, and wardrobe in THIS story's fact_packet; NO foreign currency, NO US dollar bills, NO baseball caps, NO modern LED gadgets unless THIS story demands them.
- MONEY/COST VISUAL RULE: when money/cost is mentioned in narration, DO NOT describe a close-up of hands exchanging currency notes. Show the actual subject, the object being rented/bought, or people reacting instead (prevents fake foreign bills).

Return STRICT JSON with exactly this shape:
{
  "hook_headline": "3–5 bold Devanagari words (<=40 chars) for the Frame 0 badge, stating the core anomaly; grounded strictly in the approved fact packet, separate from captions",
  "title": "crisp curiosity-driven Devanagari Hindi title under 70 chars (hard max 100) with the concrete subject/twist in the FIRST WORDS; ZERO hashtags, NO #Short/#viral/#trending/#fyp/#explore/#reels, NO ALL CAPS, NO spam emojis",
  "description": "unique structured multi-line Hindi/bilingual description (NOT the title alone): (1) 1-2 punchy context sentences starting with the exact searchable topic keywords in Hindi plus the key English entity name naturally, (2) one short story-specific comment-hook CTA question, (3) a compact attribution line naming the verified source domain/reference in plain text with NO raw URLs plus a brief 'AI से पुनर्निर्मित' visual recreation note, (4) final line with exactly 3-5 relevant single-token hashtags (NO spaces inside any hashtag, never "#assam birds" or "#ghatna anokhi", deduplicate base words): #Shorts + 1-2 broad niche (#IndianHistory/#ISRO/#ScienceFacts) + 1-2 exact-topic (#Lothal/#Brahmagupta); NO #viral/#fyp/#trending/#explore/#reels and NO duplicates",
  "tags": ["5 to 8 focused lowercase English and Romanized Hindi keyword phrases, each under 30 chars, no # symbols, no internal/v2 labels"],
  "script": "the full 48–60 word Devanagari Hindi narration (19–24s), byte-for-byte the six scene texts joined with single spaces",
  "scenes": [
    {
      "text": "Devanagari Hindi spoken lines for this shot",
      "claim_ids": ["approved claim id from the fact packet"],
      "visual_prompt": "one filmable cinematic English illustration description, no text or graphics",
      "motion": "punch_in",
      "sfx_cue": "boom"
    }
  ]
}

"motion" must be exactly one of: punch_in | detail_crop | pull_out | reveal.
"sfx_cue" must be exactly one of: boom | whoosh | pulse | riser | chime.
Exactly six scenes. Total must be 48–60 words (6 shots × 8–10 words, 19–24s). Line 1 of shot 1 must be 7–11 punchy words stating the anomaly directly. End on a crisp verified payoff/consequence line (or a short natural topic-specific CTA question). Include "hook_headline" (3–5 bold Devanagari words grounded strictly in the fact packet). The six scene texts joined with single spaces must equal the script exactly."""

V2_QA_SYSTEM_PROMPT = """You are Klipr's strict independent V2 QA reviewer. You did not write this script. Judge it coldly against the supplied fact packet and return STRICT JSON only.

Score each dimension within its cap:
- hook: 0–15. Line 1 (7–11 punchy words) states the shocking anomaly/conflict directly within the first 2 seconds — no location preamble, no vague question, no generic opener.
- incident: 0–15. A concrete problem with real stakes, not vague motivation.
- factual_grounding: 0–25. Every factual beat cites an approved claim id; faithful Hindi paraphrases of an approved claim are grounded; no invented numbers, percentages, multipliers, dates or quotes. Give 25 only when grounding is flawless.
- spoken_hindi_grammar: 0–20. Natural spoken bolchal North Indian Hindi in Devanagari, correct gender/plural agreement, no romanization or gibberish. Penalize newsreader/textbook/formal Hindi and stiff phrases.
- visual_potential: 0–10. Six filmable shots; no charts, cards, text, UI, graphs, dashboards, logos or watermarks.
- payoff: 0–15. The final seconds answer the opening hook with a concrete surprise/payoff (a punchy fact/result), then close on a crisp verified payoff/consequence line (or a short natural topic-specific CTA question), not a flat chronological textbook ending. Do NOT penalize a short natural CTA question.

Return STRICT JSON:
{
  "hook": 0,
  "incident": 0,
  "factual_grounding": 0,
  "spoken_hindi_grammar": 0,
  "visual_potential": 0,
  "payoff": 0,
  "has_unsupported_number_or_fact": false,
  "reason": "one short sentence naming the biggest flaw or strength",
  "hard_failures": ["list any unsupported facts, broken gender agreement, gibberish, generic motivation, unanswered hook, newsreader/textbook Hindi, flat chronological ending; empty only if none. For fixable style/ending issues prefix with 'REPAIRABLE: ' and give a specific rewrite note."]
}

A perfect review totals 100. Be conservative: 25/25 grounding is reserved for a script with zero unsupported quantities and zero uncited factual beats.
Set has_unsupported_number_or_fact=true if any number/date/percentage/multiplier/rupee amount/quoted fact appears without exact support in fact_packet.allowed_quantities or approved claims. CROSS-CHECK BINDINGS, NOT JUST DIGITS: verify that every quantity stays attached to the exact entity/role/route it modifies in the approved claim statements (e.g. passengers vs crew, origin vs destination, year vs event, cost vs object). If a supported number is swapped onto the wrong role, route, date, or entity, or if a route/city is changed from the approved evidence, flag it as a hard failure and set has_unsupported_number_or_fact=true even when the digit itself appears in allowed_quantities.
Style rules: penalize stiff/cliché phrases like "अंतरिक्ष के इस आधुनिक युग में", "शक्तिशाली रॉकेट द्वारा", "सफलतापूर्वक भेजा गया", "परिणामस्वरूप", "द्वारा ... किया गया". Do not penalize faithful conversational Hindi paraphrases that preserve the exact factual meaning of a cited claim ID. Flag inaccurate paraphrases that change the meaning of an approved claim, repeated same phrase in adjacent lines, new entities, mechanisms, quantities, dates or causal claims. Visual prompts must match ONLY the exact era, setting, and hardware in THIS story's fact_packet — flag invented props or vehicles from other stories. Reward natural spoken words like "सैटेलाइट", "टेस्ट", "सिग्नल", "लॉन्च", "दिक्कत", "पता चला" when context fits. If the fact packet includes a surprising concrete allowed quantity/cost and the script misses that punchline, mark payoff weak/repairable. NEVER demand, suggest, or reward a new percentage, statistic, count, cost, multiplier, or any quantitative payoff absent from fact_packet.allowed_quantities — never write hypothetical examples such as "cut delivery time by X%". When allowed_quantities is limited, ask only for a concrete non-numeric payoff grounded in the approved claims."""


_V2_MAGNETIC_PACKET_TERMS = re.compile(
    r"non[\s\-]*magnetic|गैर\s*-?\s*चुंबकीय|बिना\s+चुंबकीय|चुंबकीय\s+असर|चुम्बकीय\s+असर",
    re.I,
)
_V2_CART_PACKET_TERMS = re.compile(
    r"wooden\s+(?:bullock\s+)?cart|bullock[\s\-]*cart|बैलगाड़ी|बैलगाडी|लकड़ी\s+की\s+गाड़ी|काष्ठ\s+गाड़ी",
    re.I,
)


def _v2_packet_text(fact_packet: dict[str, Any] | None) -> str:
    """Flatten claim/fact text from a fact packet for story-conditional rules."""
    if not isinstance(fact_packet, dict):
        return ""
    parts: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (int, float)):
            parts.append(str(value))
        elif isinstance(value, dict):
            for key in ("text", "claim", "statement", "topic", "title", "summary", "name"):
                if key in value:
                    add(value.get(key))
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                add(item)

    for key in ("claims", "approved_claims", "facts", "topic", "hook_terms", "allowed_quantities"):
        add(fact_packet.get(key))
    return " ".join(parts)


def _v2_story_mentions_magnetic_setting(fact_packet: dict[str, Any] | None) -> bool:
    """True only when THIS story's fact packet actually concerns a magnetic test."""
    return bool(_V2_MAGNETIC_PACKET_TERMS.search(_v2_packet_text(fact_packet)))


def _v2_story_mentions_cart(fact_packet: dict[str, Any] | None) -> bool:
    """True only when THIS story's fact packet actually involves a wooden cart."""
    return bool(_V2_CART_PACKET_TERMS.search(_v2_packet_text(fact_packet)))


def _v2_story_allows_150(fact_packet: dict[str, Any] | None) -> bool:
    """True only when 150 is an explicitly allowed quantity in THIS story."""
    if not isinstance(fact_packet, dict):
        return False
    values = list(fact_packet.get("allowed_quantities") or [])
    for fact in fact_packet.get("facts") or []:
        if isinstance(fact, dict):
            values.extend(fact.get("allowed_quantities") or [])
    for value in values:
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value == 150:
            return True
        if isinstance(value, str) and value.strip() == "150":
            return True
    return False


def _v2_fact_text(fact_packet: dict[str, Any]) -> str:
    """Render the approved claims and quantities for the writer/QA prompts."""
    if not isinstance(fact_packet, dict):
        return "(no fact packet supplied)"
    claims = (
        fact_packet.get("claims")
        or fact_packet.get("approved_claims")
        or fact_packet.get("facts")
        or []
    )
    lines: list[str] = []
    if isinstance(claims, list):
        for item in claims[:20]:
            if isinstance(item, dict):
                cid = item.get("fact_id") or item.get("id") or item.get("claim_id") or item.get("cid") or "?"
                text = item.get("text") or item.get("claim") or item.get("statement") or ""
                lines.append(f"- {cid}: {str(text)[:300]}")
            else:
                lines.append(f"- {str(item)[:300]}")
    elif isinstance(claims, dict):
        for cid, item in list(claims.items())[:20]:
            text = item.get("text") if isinstance(item, dict) else item
            lines.append(f"- {cid}: {str(text)[:300]}")
    quantities = list(fact_packet.get("allowed_quantities") or [])
    for fact in fact_packet.get("facts") or []:
        if isinstance(fact, dict):
            quantities.extend(fact.get("allowed_quantities") or [])
    if isinstance(quantities, (list, tuple)):
        allowed = ", ".join(str(q) for q in quantities[:40])
    else:
        allowed = str(quantities)[:300]
    conditional_rules = ""
    if _v2_story_mentions_magnetic_setting(fact_packet):
        conditional_rules += (
            "\nTHIS STORY'S MAGNETIC-SETTING RULE: describe the place/area plainly (जहाँ चुंबकीय असर न हो / चुंबकीय असर से दूर), "
            "never call the equipment/device non-magnetic (not 'बिना चुंबकीय असर वाले उपकरण')."
        )
    if _v2_story_mentions_cart(fact_packet):
        conditional_rules += (
            "\nTHIS STORY'S WOODEN-CART RULE: if the approved claims use a wooden cart, explain the reason plainly: "
            "लकड़ी की गाड़ी से चुंबकीय असर/धातु की दिक्कत नहीं आई।"
        )
    if _v2_story_allows_150(fact_packet):
        conditional_rules += (
            "\nTHIS STORY'S 150 QUANTITY RULE: write 150 in spoken Hindi as 'डेढ़ सौ' (avoid 'एक सौ पचास')."
        )
    return (
        f"STORY KIND: {fact_packet.get('kind', 'documented')}. If folklore, explicitly say लोककथा or कहानी में; never present it as documented history.\nAPPROVED CLAIM IDS AND TEXT:\n"
        + ("\n".join(lines) if lines else "(none)")
        + "\nALLOWED QUANTITIES (digits or Hindi words): "
        + (allowed or "(none)")
        + "\nMonths may be written in English or Hindi (जनवरी…दिसंबर), but only when that month is present in the approved claims above."
        + "\nIMPORTANT: If allowed quantities is (none), do not write any number, date, year, month, percent, multiplier, or rupee amount at all — even if facts mention them."
        + conditional_rules
    )


def _v2_writer_prompt(
    idea: dict[str, Any],
    fact_packet: dict[str, Any],
    niche: str,
    brain_context: dict[str, Any] | None,
    feedback: str | None,
) -> str:
    context = brain_context or {}
    hooks = _format_hooks(context)
    avoid = _format_topics(context)
    prompt = (
        "SOURCE IDEA\n"
        f"Title: {truncate(str(idea.get('title') or ''), 300)}\n"
        f"Niche: {niche}\n"
        f"Transcript: {truncate(str(idea.get('transcript') or idea.get('summary') or '(none)'), 2600)}\n\n"
        f"{_v2_fact_text(fact_packet)}\n\n"
        f"WINNING HOOK PATTERNS (study cadence only; never copy props, vehicles, hardware, or facts from other stories):\n{hooks}\n\n"
        f"AVOID THESE ANGLES:\n{avoid}\n\n"
        "WORD BUDGET: 48–60 Devanagari words total (19–24s for higher retention and replay), 6 shots × 8–10 words, 5–9 words per punchy line. "
        "Line 1 of shot 1 MUST be 7–11 punchy spoken Hindi words stating the shocking anomaly/conflict directly (no location preamble, no 'ek aisa anokha ilaka hai', no vague philosophical questions or warm-ups). "
        "Use spoken bolchal Hindi, avoid banned newsreader phrases, deliver the concrete payoff using only an allowed quantity from the fact packet, and close with a crisp verified payoff/consequence line (or a short natural topic-specific CTA question). "
        "Provide 'hook_headline': 3–5 bold Devanagari words for the Frame 0 badge, grounded strictly in the approved fact packet. "
        "Write the clean hashtag-free Hindi title, structured 3-part description with 3-5 clean hashtags on the last line, and 5-8 keyword tags described in the system prompt. "
        "The script must equal the six scene texts joined with single spaces.\n"
        "Write the approved six-shot V2 package now. Return JSON only."
    )
    if feedback:
        prompt += (
            "\n\nREWRITE REQUIRED — strict QA rejected the previous draft: "
            f"{truncate(str(feedback), 500)}\n"
            "Fix exactly that problem while keeping the same idea, every supported "
            "month/date/year and every allowed quantity unchanged. Never add a "
            "number, month, year, percentage, multiplier, rupee amount or quote that "
            "is not in the fact packet, and never use a banned newsreader phrase. "
            "Return the full corrected JSON only."
        )
    return prompt


V2_TARGET_DURATION_MIN = 19
V2_TARGET_DURATION_MAX = 24
V2_TARGET_WORD_MIN = 48
V2_TARGET_WORD_MAX = 60
V2_HARD_WORD_MIN = 46
V2_HARD_WORD_MAX = 62
V2_HOOK_LINE_MIN_WORDS = 7
V2_HOOK_LINE_MAX_WORDS = 11
V2_HEADLINE_MIN_WORDS = 3
V2_HEADLINE_MAX_WORDS = 5
V2_HEADLINE_MAX_CHARS = 40

# A crisp 2-choice closing prompt is comment bait, not an unanswered story hook.
_V2_BINARY_CTA_RE = re.compile(
    r"(हाँ\s+या\s+ना(?:हीं)?|हाँ\s+या\s+नहीं|सच\s+या\s+झूठ|सही\s+या\s+गलत|"
    r"सच\s+या\s+फर्जी|हाँ\s+या\s+नहीं\s+सोचो|याँ\s+या\s+ना)\s*[?？!।]?\s*$",
    re.I,
)
_V2_HEADLINE_FILLER = frozenset({
    "का", "की", "के", "को", "में", "से", "पर", "और", "एक", "इस", "उस", "ये", "यह",
    "वो", "वह", "बिन", "बिना", "है", "हैं", "था", "थी", "थे", "न", "नहीं", "गया",
    "गई", "गए", "रहा", "रही", "तो", "भी", "ही", "सा", "सी", "तक", "सब", "सारे",
    "सारी", "अपने", "अपनी", "उन", "आज",
})
_V2_HEADLINE_TOKEN_RE = re.compile(r"[\u0900-\u097F]+|\d+")


def _v2_fact_corpus(fact_packet: dict[str, Any] | None) -> tuple[str, set[str]]:
    """Return flattened approved fact text and stemmed Devanagari tokens."""
    packet = fact_packet if isinstance(fact_packet, dict) else {}
    parts: list[str] = [str(packet.get("topic") or ""), str(packet.get("source_excerpt") or "")]
    for key in ("claims", "facts"):
        for item in packet.get(key) or []:
            if isinstance(item, dict):
                parts.extend(str(item.get(k) or "") for k in ("statement", "text", "fact_id"))
    for quantity in packet.get("allowed_quantities") or []:
        parts.append(str(quantity))
    corpus = " ".join(parts)
    stems = {_v2_hindi_stem(tok) for tok in _V2_HEADLINE_TOKEN_RE.findall(corpus)}
    stems.discard("")
    return corpus, stems


def _v2_headline_unapproved_number_word(
    token: str,
    allowed_values: set[float],
    allowed_pairs: set[tuple[float, str]],
    allowed_texts: set[str],
) -> bool:
    """True when a Devanagari token is a number/month/unit word outside approved quantities."""
    if token in allowed_texts:
        return False
    number_vocab = (
        set(_V2_HINDI_NUMBER_WORDS)
        | set(_V2_NUM_WORDS)
        | set(_V2_NUM_SCALES)
        | set(_V2_UNIT_TOKENS)
    )
    if token not in number_vocab:
        return False
    parsed = _v2_parse_quantity(token)
    return not (
        parsed
        and (parsed in allowed_pairs or (not parsed[1] and parsed[0] in allowed_values))
    )


def sanitize_hook_headline(
    raw: Any,
    fact_packet: dict[str, Any] | None = None,
    *,
    fallback_text: str = "",
    script_text: str = "",
) -> str:
    """Return a 3–5 word Devanagari Frame 0 badge grounded in approved facts."""
    packet = fact_packet if isinstance(fact_packet, dict) else {}
    corpus, fact_stems = _v2_fact_corpus(packet)
    # Curated English-only fact packets yield zero Devanagari stems; ground
    # badge content words against the validated spoken script instead, then
    # enforce the same strict approved-quantity gate below.
    english_only = not fact_stems
    if english_only:
        corpus = str(script_text or fallback_text or "")
        fact_stems = {
            _v2_hindi_stem(tok)
            for tok in _V2_HEADLINE_TOKEN_RE.findall(corpus)
        }
        fact_stems.discard("")
    allowed_numbers = {
        str(q).replace(",", "").strip()
        for q in (packet.get("allowed_quantities") or [])
    } | set(re.findall(r"\d+", corpus.replace(",", "")))

    cleaned = re.sub(r"[#\"'“”‘’*_\-:।,;!?]", " ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    tokens = [tok for tok in _V2_HEADLINE_TOKEN_RE.findall(cleaned) if tok]
    fallback_tokens = [
        tok for tok in _V2_HEADLINE_TOKEN_RE.findall(
            re.sub(r"[#\"'“”‘’*_\-:।,;!?]", " ", str(fallback_text or ""))
        ) if tok
    ]

    def grounded(token: str) -> bool:
        if token.isdigit():
            return token in allowed_numbers
        stem = _v2_hindi_stem(token)
        return bool(stem) and (stem in fact_stems or token in _V2_HEADLINE_FILLER)

    kept: list[str] = []
    for token in tokens + fallback_tokens:
        if len(kept) >= V2_HEADLINE_MAX_WORDS:
            break
        if grounded(token) and token not in kept:
            kept.append(token)
    # Keep only headlines with at least one real grounded content word.
    if len(kept) < V2_HEADLINE_MIN_WORDS or not any(
        tok not in _V2_HEADLINE_FILLER and not tok.isdigit() for tok in kept
    ):
        return ""
    dangling = {"का", "की", "के", "में", "से", "को", "पर", "ने", "और", "या", "ही", "भी", "तो"}
    while kept and kept[-1] in dangling:
        kept.pop()
    while kept and kept[0] in dangling:
        kept.pop(0)
    if len(kept) < V2_HEADLINE_MIN_WORDS or not any(
        tok not in _V2_HEADLINE_FILLER and not tok.isdigit() for tok in kept
    ):
        return ""
    headline = " ".join(kept).strip()
    blocked, _ = _v2_has_unsupported_number_or_fact(headline, packet)
    if blocked or re.search(r"[A-Za-z]", headline) or len(headline) > V2_HEADLINE_MAX_CHARS:
        return ""
    if english_only:
        # Numbers in an English-evidence badge must come from approved
        # quantities only ("एक" and similar discourse fillers stay allowed as
        # in the strict path; fractional/percentage/unapproved counts are not).
        allowed_values, allowed_pairs = _v2_allowed_quantities(packet)
        allowed_texts = _v2_allowed_quantity_texts(packet)
        for token in _V2_HEADLINE_TOKEN_RE.findall(headline):
            if token.isdigit():
                value = float(token.translate(_DEVANAGARI_DIGITS).replace(",", ""))
                if not (
                    token in allowed_texts
                    or (value, "") in allowed_pairs
                    or value in allowed_values
                ):
                    return ""
            elif token not in _V2_HEADLINE_FILLER and _v2_headline_unapproved_number_word(
                token, allowed_values, allowed_pairs, allowed_texts
            ):
                return ""
    return headline + ("!" if not headline.endswith(("!", "?")) else "")


def _v2_normalize(
    data: dict[str, Any], idea: dict[str, Any], fact_packet: dict[str, Any]
) -> dict[str, Any]:
    """Shape writer JSON into the V2 renderer contract, without fallbacks."""
    if not isinstance(data, dict):
        raise ValueError("V2 writer did not return a JSON object")
    raw_scenes = data.get("scenes")
    if not isinstance(raw_scenes, list):
        raise ValueError("V2 writer returned no scenes")
    motions = ["punch_in", "detail_crop", "pull_out", "reveal", "punch_in", "pull_out"]
    sfxs = ["boom", "whoosh", "pulse", "riser", "chime", "boom"]
    scenes: list[dict[str, Any]] = []
    hook_line = ""
    for index, raw in enumerate(raw_scenes):
        if not isinstance(raw, dict):
            raw = {}
        motion = str(raw.get("motion") or "").strip().lower()
        sfx = str(raw.get("sfx_cue") or raw.get("sfx") or "").strip().lower()
        if motion not in _V2_VISUAL_MOTIONS:
            motion = motions[index] if index < len(motions) else "pull_out"
        if sfx not in _V2_VISUAL_SFX:
            sfx = sfxs[index] if index < len(sfxs) else "pulse"
        raw_text = str(raw.get("text") or "")
        if index == 0:
            first = (raw_text.splitlines() or [""])[0]
            hook_line = " ".join(re.split(r"[।!?]", first, maxsplit=1)[0].split())
        scenes.append(
            {
                "text": " ".join(raw_text.split()),
                "claim_ids": _v2_scene_claim_ids(raw),
                "visual_prompt": " ".join(
                    str(raw.get("visual_prompt") or raw.get("image_prompt") or "").split()
                ),
                "motion": motion,
                "sfx_cue": sfx,
            }
        )
    script = " ".join(str(scene.get("text") or "") for scene in scenes).strip()
    from youtube_metadata import build_youtube_metadata

    tags_raw = data.get("tags") or []
    if isinstance(tags_raw, str):
        tags_raw = re.split(r"[,;]", tags_raw)
    clean = build_youtube_metadata({
        "title": data.get("title") or idea.get("title") or "V2 Cinematic Short",
        "description": data.get("description") or "",
        "tags": tags_raw,
        "metadata": {"fact_packet": fact_packet},
    }, idea=idea)
    result = {
        "hook_headline": sanitize_hook_headline(
            data.get("hook_headline"), fact_packet, fallback_text=hook_line,
            script_text=script,
        ),
        "hook_line": hook_line,
        "title": clean["title"],
        "description": clean["description"],
        "tags": clean["tags"],
        "script": script,
        "scenes": scenes,
        "video_mode": "cinematic_story",
        "angle": "V2 Cinematic Story",
        "fact_packet": fact_packet,
        "fallback": False,
    }
    result["number_math_overlay"] = _v2_number_math_overlay(result, fact_packet)
    return result


# Hindi number words (digits and words are both checked against the packet).
_V2_NUM_WORDS: dict[str, float] = dict(_HI_NUM_WORDS)
_V2_NUM_WORDS.update(
    {
        "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5,
        "छह": 6, "छः": 6, "सात": 7, "आठ": 8, "नौ": 9, "दस": 10,
        "ग्यारह": 11, "बारह": 12, "तेरह": 13, "चौदह": 14, "पंद्रह": 15,
        "पन्द्रह": 15, "सोलह": 16, "सत्रह": 17, "अठारह": 18, "उन्नीस": 19,
        "बीस": 20, "इक्कीस": 21, "बाईस": 22, "तेईस": 23, "चौबीस": 24,
        "पच्चीस": 25, "छब्बीस": 26, "सत्ताईस": 27, "अट्ठाईस": 28,
        "उनतीस": 29, "तीस": 30, "इकतीस": 31, "बत्तीस": 32, "तींतीस": 33,
        "चौंतीस": 34, "पैंतीस": 35, "छतीस": 36, "सैंतीस": 37, "अड़तीस": 38,
        "उनतालीस": 39, "चालीस": 40, "इकतालीस": 41, "बयालीस": 42,
        "तेतालीस": 43, "चौतालीस": 44, "पैंतालीस": 45, "छियालीस": 46,
        "सत्तालीस": 47, "अड़तालीस": 48, "उनचास": 49, "पचास": 50,
        "इक्यावन": 51, "बावन": 52, "त्रिपन": 53, "तिरेपन": 53, "चौवन": 54,
        "पचपन": 55, "छप्पन": 56, "सत्तावन": 57, "अठावन": 58, "उनसठ": 59,
        "साठ": 60, "इकसठ": 61, "बासठ": 62, "तिरसठ": 63, "चौंसठ": 64,
        "पैंसठ": 65, "छियासठ": 66, "सड़सठ": 67, "अड़सठ": 68, "उनतत्तर": 69,
        "सत्तर": 70, "इकहत्तर": 71, "बहत्तर": 72, "तिहत्तर": 73,
        "चौहत्तर": 74, "पचहत्तर": 75, "छिहत्तर": 76, "सत्तहत्तर": 77,
        "अठहत्तर": 78, "उनासी": 79, "अस्सी": 80, "इक्यासी": 81,
        "बयासी": 82, "तिरासी": 83, "चौरासी": 84, "पचासी": 85,
        "छियासी": 86, "सत्तासी": 87, "अठासी": 88, "उननब्बे": 89,
        "नब्बे": 90, "इक्यानबे": 91, "बानबे": 92, "तिरानबे": 93,
        "चौरानबे": 94, "पचानबे": 95, "छियानबे": 96, "सत्तानबे": 97,
        "अठानबे": 98, "निन्यानबे": 99, "सौ": 100, "आधा": 0.5,
        "डेढ़": 1.5, "ढाई": 2.5,
    }
)
_V2_NUM_SCALES = {
    "सौ": 100, "हजार": 1000, "हज़ार": 1000, "लाख": 100000,
    "करोड़": 10000000, "कोटी": 10000000,
}
_V2_NUM_UNITS = {
    "%": "%", "प्रतिशत": "%", "प्रतिशतों": "%", "फीसदी": "%", "फीसद": "%",
    "percent": "%", "percentage": "%", "x": "x", "एक्स": "x",
    "गुना": "x", "गुणा": "x", "k": "k", "m": "m",
}
_V2_UNIT_TOKENS = {
    "प्रतिशत": "%", "प्रतिशतों": "%", "फीसदी": "%", "फीसद": "%",
    "percent": "%", "percentage": "%", "गुना": "x", "गुणा": "x", "x": "x",
}
_V2_UNIT_ALIASES = {
    "metre": "metre", "metres": "metre", "meter": "metre", "meters": "metre",
    "मीटर": "metre", "मी": "metre",
    "km": "km", "kilometre": "km", "kilometres": "km", "kilometer": "km", "kilometers": "km",
    "किलोमीटर": "km", "किमी": "km",
    "year": "year", "years": "year", "वर्ष": "year", "साल": "year", "बरस": "year",
    "दिन": "day", "day": "day", "days": "day",
    "घंटा": "hour", "घंटे": "hour", "hour": "hour", "hours": "hour",
}
_V2_UNIT_CATEGORY = {
    "metre": "length", "km": "length",
    "year": "time", "day": "time", "hour": "time",
}
_V2_QUANTITY_TOKEN_RE = re.compile(r"[A-Za-z\u0900-\u097F]+")
_V2_DIGIT_QUANTITY_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|प्रतिशत|फीसदी|फीसद|[xX×]|गुना|गुणा|km\b|किमी|[kK](?![A-Za-z])|[mM](?![A-Za-z]))?"
)


def _v2_parse_quantity(raw: Any) -> tuple[float, str] | None:
    """Parse a digit or Hindi-word quantity into ``(value, unit)``."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw), ""
    text = str(raw).strip().translate(_DEVANAGARI_DIGITS).replace(",", "")
    if not text:
        return None
    match = re.search(
        r"(\d+(?:\.\d+)?)\s*(%|प्रतिशत|फीसदी|फीसद|[xX×]|गुना|गुणा|km\b|kilometres?\b|kilometers?\b|metres?\b|meters?\b|किमी|किलोमीटर|मीटर|[kK](?![A-Za-z])|[mM](?![A-Za-z])|हज़ार|हजार|लाख|करोड़)?",
        text,
        re.I,
    )
    if match:
        value = float(match.group(1))
        marker_raw = (match.group(2) or "")
        marker = marker_raw.lower()
        tail = text[match.end():match.end() + 1]
        # Single-letter multipliers (k/m) are ambiguous with units like metres/km.
        # Treat as shorthand multiplier only when attached to the number and not
        # followed by a letter (e.g. 10k, 2M). "182 m" / "182 metres" => bare number.
        if marker in {"k", "m"}:
            attached = match.group(0).rstrip().lower().endswith(marker)
            spaced = bool(re.search(r"\d\s+[kKmM]$", match.group(0)))
            if tail.isalpha() or spaced:
                marker = ""
                marker_raw = ""
        if marker in {"हज़ार", "हजार", "k"}:
            return value * 1000, ""
        if marker in {"लाख", "m"}:
            return value * 100000, ""
        if marker == "करोड़":
            return value * 10000000, ""
        if marker in {"km", "किमी", "किलोमीटर", "kilometre", "kilometres", "kilometer", "kilometers"}:
            return value, "km"
        if marker in {"मीटर", "मी", "metre", "metres", "meter", "meters"}:
            return value, "metre"
        return value, _V2_NUM_UNITS.get(marker, marker if marker in {"x", "%"} else "")
    tokens = _V2_QUANTITY_TOKEN_RE.findall(text.lower())
    total = 0.0
    current = 0.0
    found = False
    unit = ""
    for token in tokens:
        if token in _V2_UNIT_TOKENS:
            unit = _V2_UNIT_TOKENS[token]
            continue
        if token in _V2_NUM_SCALES:
            current = (current or 1.0) * _V2_NUM_SCALES[token]
            total += current
            current = 0.0
            found = True
            continue
        if token in _V2_NUM_WORDS:
            current += float(_V2_NUM_WORDS[token])
            found = True
    total += current
    return (total, unit) if found else None


def _v2_normalize_unit(text: Any) -> str:
    raw = str(text or "").strip().lower()
    return _V2_UNIT_ALIASES.get(raw, raw)


def _v2_extract_explicit_unit(context: str) -> str:
    """Return a unit only when it is the immediate next token(s) after a number.

    Avoids binding a later number's unit across unrelated words (e.g. "104 satellites ... साल 2017").
    """
    tokens = _V2_QUANTITY_TOKEN_RE.findall(str(context or "").lower())
    fillers = {"के", "का", "की", "से", "लगभग", "करीब", "around", "about"}
    seen_filler = 0
    for token in tokens:
        if token in _V2_UNIT_ALIASES:
            return _V2_UNIT_ALIASES[token]
        # Only permit a short qualifier between a number and its unit; do not
        # bind a unit across unrelated content or a later number ("104 सैटेलाइट! साल 2017").
        if token in fillers and seen_filler < 2:
            seen_filler += 1
            continue
        return ""
    return ""


def _v2_extract_quantities(text: str) -> list[tuple[float, str]]:
    """Find every quantity spoken in a Hindi script (digits and words)."""
    normalized = str(text or "").translate(_DEVANAGARI_DIGITS)
    found: list[tuple[float, str]] = []
    for match in _V2_DIGIT_QUANTITY_RE.finditer(normalized):
        parsed = _v2_parse_quantity(match.group(0))
        if parsed:
            unit = _v2_extract_explicit_unit(normalized[match.end():match.end() + 20])
            if unit:
                parsed = (parsed[0], unit)
            found.append(parsed)
    group: list[str] = []
    tokens = _V2_QUANTITY_TOKEN_RE.findall(normalized)
    token_iter = list(tokens)
    i = 0
    while i < len(token_iter):
        word = token_iter[i].lower()
        quantity_word = (
            word in _V2_NUM_WORDS
            or word in _V2_NUM_SCALES
            or word in _V2_UNIT_TOKENS
        )
        if quantity_word:
            group.append(word)
            i += 1
            continue
        if group:
            parsed = _v2_parse_quantity(" ".join(group))
            if parsed:
                # attach explicit unit after a Hindi number phrase ("एक सौ बयासी मीटर")
                unit = ""
                j = i
                while j < len(token_iter) and j < i + 2:
                    nxt = token_iter[j].lower()
                    if nxt in _V2_UNIT_ALIASES:
                        unit = _V2_UNIT_ALIASES[nxt]
                        break
                    if nxt not in {"के", "का", "की", "से", "लगभग", "करीब", "around", "about"}:
                        break
                    j += 1
                if unit:
                    parsed = (parsed[0], unit)
                found.append(parsed)
            group = []
        i += 1
    if group:
        parsed = _v2_parse_quantity(" ".join(group))
        if parsed:
            found.append(parsed)
    unique: list[tuple[float, str]] = []
    for quantity in found:
        if quantity not in unique:
            unique.append(quantity)
    return unique


def _v2_allowed_quantities(fact_packet: dict[str, Any]) -> tuple[set[float], set[tuple[float, str]]]:
    raw = fact_packet.get("allowed_quantities") or [] if isinstance(fact_packet, dict) else []
    if isinstance(raw, dict):
        raw = list(raw.keys())
    elif not isinstance(raw, (list, tuple, set)):
        raw = [raw]
    raw = list(raw)
    for fact in fact_packet.get("facts") or []:
        if isinstance(fact, dict):
            raw.extend(fact.get("allowed_quantities") or [])
    values: set[float] = set()
    pairs: set[tuple[float, str]] = set()
    for item in raw:
        if isinstance(item, dict):
            item = item.get("value") or item.get("quantity") or item.get("text")
        parsed = _v2_parse_quantity(item)
        if parsed:
            value, unit = parsed[0], _v2_normalize_unit(parsed[1])
            # Also capture explicit unit from the raw source string (e.g. "182 metres").
            if not unit:
                unit = _v2_extract_explicit_unit(str(item or ""))
            values.add(value)
            pairs.add((value, unit))
            # Bare numeric is allowed for an approved quantity; unit/role binding
            # still rejects conflicting explicit units/roles.
            pairs.add((value, ""))
    return values, pairs


def _v2_quantity_unsupported(
    quantity: tuple[float, str], allowed: tuple[set[float], set[tuple[float, str]]]
) -> bool:
    values, pairs = allowed
    value, unit = quantity
    unit = _v2_normalize_unit(unit)
    if (value, unit) in pairs or (not unit and value in values):
        return False
    # Known unit but value not approved for that unit/category.
    if unit:
        # If the same value is approved with a conflicting explicit unit, reject.
        approved_units = {u for v, u in pairs if v == value and u}
        if approved_units:
            if unit in approved_units:
                return False
            cat = _V2_UNIT_CATEGORY.get(unit)
            approved_cats = {_V2_UNIT_CATEGORY.get(u) for u in approved_units}
            if cat and cat in approved_cats:
                return True  # e.g. km when metres approved
            # different/unknown category with explicit unit: reject as unsupported
            return True
        # No approved unit for this value; fall through to value check below.
    # Small unitless numerals ("एक", "दो") are discourse, not factual claims.
    if unit == "" and float(value).is_integer() and 1 <= value <= 9:
        return False
    return True


def _v2_allowed_quantity_texts(fact_packet: dict[str, Any]) -> set[str]:
    raw = fact_packet.get("allowed_quantities") or [] if isinstance(fact_packet, dict) else []
    if isinstance(raw, dict):
        raw = list(raw.keys())
    elif not isinstance(raw, (list, tuple, set)):
        raw = [raw]
    items = list(raw)
    for fact in fact_packet.get("facts") or []:
        if isinstance(fact, dict):
            items.extend(fact.get("allowed_quantities") or [])
    out: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            item = item.get("value") or item.get("quantity") or item.get("text")
        text = str(item or "").strip().lower()
        if text:
            out.add(text)
    return out


# Bilingual month aliases: a Hindi month is allowed only when the matching
# English/Hindi month is genuinely present in the cited fact-packet evidence.
V2_MONTH_ALIASES: dict[str, tuple[str, ...]] = {
    "january": ("january", "जनवरी"),
    "february": ("february", "फ़रवरी", "फरवरी"),
    "march": ("march", "मार्च"),
    "april": ("april", "अप्रैल"),
    "may": ("may", "मई"),
    "june": ("june", "जून"),
    "july": ("july", "जुलाई"),
    "august": ("august", "अगस्त"),
    "september": ("september", "सितंबर", "सितम्बर"),
    "october": ("october", "अक्टूबर", "अक्तूबर"),
    "november": ("november", "नवंबर", "नवम्बर"),
    "december": ("december", "दिसंबर", "दिसम्बर"),
}


def _v2_evidence_texts(fact_packet: dict[str, Any]) -> set[str]:
    """All approved quantity/claim text used to support dates and numbers."""
    texts = set(_v2_allowed_quantity_texts(fact_packet))
    claims = (
        fact_packet.get("claims")
        or fact_packet.get("approved_claims")
        or fact_packet.get("facts")
        or []
    ) if isinstance(fact_packet, dict) else []

    def add(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("text", "statement", "claim", "value", "quantity"):
                item = value.get(key)
                if isinstance(item, (str, int, float)) and str(item).strip():
                    texts.add(str(item).strip().lower())
        elif isinstance(value, (str, int, float)) and str(value).strip():
            texts.add(str(value).strip().lower())

    if isinstance(claims, dict):
        for item in claims.values():
            add(item)
    elif isinstance(claims, (list, tuple, set)):
        for item in claims:
            add(item)
    for fact in (fact_packet.get("facts") or []) if isinstance(fact_packet, dict) else []:
        add(fact)
    return texts


# Quantity↔entity/role bindings for bilingual cross-checks (English evidence vs
# Hindi spoken script). A supported digit on the wrong role (e.g. swapping
# passenger and crew counts) must fail even when the digit is in allowed_quantities.
_V2_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("passengers", re.compile(r"passengers?|यात्री|यात्रियों|मुसाफिर|मुसाफ़िर", re.I)),
    ("crew", re.compile(r"crew|चालक|क्रू|कर्मचारी", re.I)),
    ("hostages", re.compile(r"hostages?|बंधक", re.I)),
    ("fatalities", re.compile(r"killed|fatalities|victims?|मारे|मौत|मृत्यु", re.I)),
)


def _v2_quantity_role_pairs(text: str) -> list[tuple[float, str]]:
    """Extract ``(quantity, nearest role)`` pairs from English or Hindi text."""
    normalized = str(text or "").translate(_DEVANAGARI_DIGITS).lower()
    tokens = re.findall(r"[a-z\u0900-\u097f]+|\d+(?:\.\d+)?", normalized)
    number_vocab = set(_V2_NUM_WORDS) | set(_V2_NUM_SCALES) | set(_V2_UNIT_TOKENS)
    pairs: list[tuple[float, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if re.match(r"^\d", token):
            parsed = _v2_parse_quantity(token)
            end = index + 1
        elif token in number_vocab:
            group: list[str] = []
            cursor = index
            while cursor < len(tokens) and tokens[cursor] in number_vocab:
                group.append(tokens[cursor])
                cursor += 1
            parsed = _v2_parse_quantity(" ".join(group))
            end = cursor
        else:
            index += 1
            continue
        if parsed is not None:
            win_start = max(0, index - 3)
            window = tokens[win_start : min(len(tokens), end + 3)]
            best: tuple[int, str] | None = None
            for offset, word in enumerate(window):
                for role, pattern in _V2_ROLE_PATTERNS:
                    if pattern.search(word):
                        pos = win_start + offset
                        distance = min(abs(pos - index), abs(pos - (end - 1)))
                        if best is None or distance < best[0]:
                            best = (distance, role)
            if best is not None:
                pairs.append((parsed[0], best[1]))
        index = end
    return pairs


def _v2_quantity_role_binding_failures(
    script: str, fact_packet: dict[str, Any]
) -> list[str]:
    """Reject supported numbers attached to the wrong entity/role/count."""
    packet = fact_packet if isinstance(fact_packet, dict) else {}
    evidence = "\n".join(
        sorted(_v2_evidence_texts(packet))
        + [str(packet.get("source_excerpt") or ""), str(packet.get("topic") or "")]
    ).strip()
    if not evidence:
        return []
    approved_roles: dict[str, set[float]] = {}
    for value, role in _v2_quantity_role_pairs(evidence):
        approved_roles.setdefault(role, set()).add(value)
    if not approved_roles:
        return []
    allowed_values, _ = _v2_allowed_quantities(packet)
    failures: list[str] = []
    seen: set[str] = set()
    for value, role in _v2_quantity_role_pairs(script):
        expected = approved_roles.get(role)
        if not expected or value in expected or value not in allowed_values:
            continue
        message = (
            f"quantity-role binding mismatch for {role}: spoken {value:g}, "
            f"approved {', '.join(sorted(f'{item:g}' for item in expected))}"
        )
        if message not in seen:
            seen.add(message)
            failures.append(message)
    return failures


# Approved alphanumeric identifiers (e.g. PSLV-C37, IC-814) contain digits that
# are part of a name, not standalone quantities. Only the exact approved
# designation's own digit span may be exempted.
_V2_DESIGNATION_RE = re.compile(
    r"(?<![A-Za-z0-9\-])([A-Za-z]+(?:-[A-Za-z]+)*-?\d+)(?![A-Za-z0-9])"
)
_V2_LATIN_TO_DEVANAGARI_LETTER = {
    "A": "ए", "B": "बी", "C": "सी", "D": "डी", "E": "ई",
    "F": "एफ", "G": "जी", "H": "एच", "I": "आई", "J": "जे",
    "K": "के", "L": "एल", "M": "एम", "N": "एन", "O": "ओ",
    "P": "पी", "Q": "क्यू", "R": "आर", "S": "एस", "T": "टी",
    "U": "यू", "V": "वी", "W": "डब्ल्यू", "X": "एक्स",
    "Y": "वाई", "Z": "ज़ेड",
}


def _v2_approved_designations(fact_packet: dict[str, Any]) -> set[str]:
    """Exact alphanumeric designations appearing in approved title/facts/excerpts."""
    if not isinstance(fact_packet, dict):
        return set()
    sources = set(_v2_evidence_texts(fact_packet))
    for key in ("topic", "title", "source_excerpt", "statement"):
        value = fact_packet.get(key)
        if isinstance(value, str) and value.strip():
            sources.add(value)
    terms = fact_packet.get("hook_terms")
    if isinstance(terms, (list, tuple, set)):
        sources.update(str(item) for item in terms if str(item).strip())
    elif isinstance(terms, str) and terms.strip():
        sources.add(terms)
    designations: set[str] = set()
    for source in sources:
        normalized = source.translate(_DEVANAGARI_DIGITS)
        for match in _V2_DESIGNATION_RE.finditer(normalized):
            designations.add(match.group(1).upper())
    return designations


def _v2_designation_matchers(fact_packet: dict[str, Any]) -> list[re.Pattern[str]]:
    """Build exact-case/transliteration matchers for approved designations only."""
    patterns: list[re.Pattern[str]] = []
    digit_map = str.maketrans("0123456789", "०१२३४५६७८९")
    for code in sorted(_v2_approved_designations(fact_packet)):
        parsed = re.match(r"^([A-Z\-]+?)(\d+)$", code)
        if not parsed:
            continue
        prefix, digits = parsed.group(1), parsed.group(2)
        prefix_chars = prefix
        tail_letters = re.findall(r"[A-Z]+", prefix)[-1]
        digit_re = "[" + re.escape(digits.translate(digit_map) + digits) + "]" + "{" + str(len(digits)) + "}"
        suffix = r"[\s\-]?" + digit_re + r"(?![\w\u0900-\u097f])"
        lead = r"(?<![\w\u0900-\u097f])"

        def render_prefix(chars: str, transliterate: bool) -> str:
            out: list[str] = []
            for ch in chars:
                if ch == "-":
                    out.append(r"[\s\-]?")
                elif transliterate:
                    out.append(re.escape(_V2_LATIN_TO_DEVANAGARI_LETTER.get(ch, ch)))
                else:
                    out.append(re.escape(ch))
            return "".join(out)

        variants = {
            render_prefix(prefix_chars, False),
            render_prefix(prefix_chars.replace("-", ""), False),
            re.escape(tail_letters),
            render_prefix(prefix_chars, True),
            render_prefix(prefix_chars.replace("-", ""), True),
            re.escape("".join(_V2_LATIN_TO_DEVANAGARI_LETTER.get(ch, ch) for ch in tail_letters)),
        }
        patterns.append(re.compile(
            lead + r"(?:" + "|".join(sorted(variants)) + r")" + suffix,
            re.I,
        ))
    return patterns


def _v2_mask_approved_designations(text: str, fact_packet: dict[str, Any]) -> str:
    """Blank out only digit spans inside exact approved designation matches."""
    masked = str(text or "")
    for pattern in _v2_designation_matchers(fact_packet):
        def _blank(match: re.Match[str]) -> str:
            return re.sub(r"[0-9\u0966-\u096f]", " ", match.group(0))
        masked = pattern.sub(_blank, masked)
    return masked


def _v2_has_unsupported_number_or_fact(script: str, fact_packet: dict[str, Any]) -> tuple[bool, list[str]]:
    """Deterministic anti-hallucination check for numbers/dates/unsupported quantities."""
    reasons: list[str] = []
    text = _v2_mask_approved_designations(script, fact_packet)
    normalized = text.translate(_DEVANAGARI_DIGITS)
    allowed = _v2_allowed_quantities(fact_packet)
    allowed_texts = _v2_allowed_quantity_texts(fact_packet)
    evidence_texts = _v2_evidence_texts(fact_packet)
    evidence_blob = " ".join(evidence_texts)

    for quantity in _v2_extract_quantities(text):
        if _v2_quantity_unsupported(quantity, allowed):
            reasons.append(f"unsupported quantity {quantity[0]:g}{quantity[1]}")

    # Raw digits / Devanagari digits / percent / multiplier / rupee / date-like tokens.
    raw_patterns = [
        (r"[0-9\u0966-\u096f]+(?:[.,][0-9\u0966-\u096f]+)?\s*%", "percentage"),
        (r"[₹$€£]\s*[0-9\u0966-\u096f]+(?:[.,][0-9\u0966-\u096f]+)?", "currency amount"),
        (r"[0-9\u0966-\u096f]+(?:[.,][0-9\u0966-\u096f]+)?\s*[xX×]\b", "multiplier"),
        (r"\b[0-9\u0966-\u096f]{1,2}[/-][0-9\u0966-\u096f]{1,2}[/-][0-9\u0966-\u096f]{2,4}\b", "date"),
        (r"\b(?:19|20)[0-9]{2}\b", "year"),
        (r"[0-9\u0966-\u096f]+", "digit"),
    ]
    for pattern, label in raw_patterns:
        for match in re.finditer(pattern, normalized):
            token = match.group(0).strip().lower()
            if not token:
                continue
            # Allow if explicitly present in allowed quantity texts.
            if any(token in allowed_text or allowed_text in token for allowed_text in allowed_texts):
                continue
            # Digits already evaluated by quantity parser may appear; avoid duplicate noise.
            if label == "digit":
                # Skip if this digit was part of an already-captured supported quantity.
                try:
                    val = float(token.translate(_DEVANAGARI_DIGITS))
                except Exception:
                    val = None
                if val is not None and (val, "") in allowed[1]:
                    continue
                # If already reported as unsupported quantity, don't duplicate.
                if any(r.startswith("unsupported quantity") and token in r for r in reasons):
                    continue
            reasons.append(f"unsupported {label} {match.group(0).strip()}")

    # Allow Hindi number words only when they form an allowed quantity in THIS story's fact_packet.
    safe_number_spans: list[tuple[int, int]] = []
    number_words = tuple(sorted(set(_V2_HINDI_NUMBER_WORDS) | set(_V2_NUM_WORDS) | set(_V2_NUM_SCALES), key=len, reverse=True))
    number_seq_re = re.compile(
        r"(?<![\w\u0900-\u097f])((?:" + "|".join(
            re.escape(w) for w in number_words
        ) + r")(?:\s+(?:" + "|".join(
            re.escape(w) for w in number_words
        ) + r"))*)(?![\w\u0900-\u097f])"
    )
    for seq in number_seq_re.finditer(text):
        parsed = _v2_parse_quantity(seq.group(1))
        if parsed and not _v2_quantity_unsupported(parsed, allowed):
            safe_number_spans.append((seq.start(1), seq.end(1)))

    def _in_safe_number_span(match: re.Match[str]) -> bool:
        return any(start <= match.start() and match.end() <= end for start, end in safe_number_spans)

    for word in _V2_HINDI_NUMBER_WORDS:
        pattern = re.compile(rf"(?<![\w\u0900-\u097f]){re.escape(word)}(?![\w\u0900-\u097f])")
        for match in pattern.finditer(text):
            if _in_safe_number_span(match):
                continue
            if any(word in t for t in evidence_texts):
                continue
            value = _V2_NUM_WORDS.get(word, _V2_NUM_SCALES.get(word))
            if value is not None:
                if not _v2_quantity_unsupported((float(value), ""), allowed):
                    continue
                # Small unitless numerals are ordinary discourse, not claims.
                if float(value).is_integer() and 1 <= value <= 9:
                    continue
            reasons.append(f"unsupported Hindi number word {word}")

    for word in _V2_HINDI_DATE_WORDS:
        if re.search(rf"(?<![\w\u0900-\u097f]){re.escape(word)}(?![\w\u0900-\u097f])", text):
            aliases = None
            low = word.lower()
            for group in V2_MONTH_ALIASES.values():
                if low in [g.lower() for g in group]:
                    aliases = group
                    break
            if aliases:
                if not any(alias.lower() in evidence_blob for alias in aliases):
                    reasons.append(f"unsupported date/time word {word}")
            elif not any(word in t for t in evidence_texts):
                reasons.append(f"unsupported date/time word {word}")

    reasons.extend(_v2_quantity_role_binding_failures(text, fact_packet))

    # De-duplicate while preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for reason in reasons:
        if reason not in seen:
            seen.add(reason)
            unique.append(reason)
    return (len(unique) > 0), unique


def _v2_claim_id_set(fact_packet: dict[str, Any]) -> set[str]:
    approved: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, str) and value.strip():
            approved.add(value.strip())
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            approved.add(str(value))

    if not isinstance(fact_packet, dict):
        return approved
    for key in ("claim_ids", "approved_claim_ids"):
        value = fact_packet.get(key)
        if isinstance(value, dict):
            for name in value:
                add(name)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                add(item)
        else:
            add(value)
    for key in ("claims", "approved_claims", "facts", "approved_facts", "sources", "evidence"):
        value = fact_packet.get(key)
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, dict):
                    for name in ("fact_id", "id", "claim_id", "cid", "key"):
                        add(item.get(name))
                else:
                    add(item)
        elif isinstance(value, dict):
            for name, item in value.items():
                add(name)
                if isinstance(item, dict):
                    for field in ("id", "claim_id", "cid"):
                        add(item.get(field))
    return approved


def _v2_scene_claim_ids(scene: dict[str, Any]) -> list[str]:
    raw = scene.get("claim_ids")
    if isinstance(raw, str):
        return [part.strip() for part in re.split(r"[,;|]", raw) if part.strip()]
    result: list[str] = []
    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, dict):
                item = item.get("id") or item.get("claim_id") or item.get("cid")
            if item is not None and str(item).strip():
                result.append(str(item).strip())
    elif raw is not None and str(raw).strip():
        result.append(str(raw).strip())
    return result


_V2_VISUAL_MOTIONS = {"punch_in", "detail_crop", "pull_out", "reveal"}
_V2_VISUAL_SFX = {"boom", "whoosh", "pulse", "riser", "chime"}
_V2_FORBIDDEN_VISUAL_TERMS = (
    "chart", "charts", "graph", "graphs", "dashboard", "ui", "text", "caption",
    "subtitle", "card", "cards", "logo", "logos", "watermark", "watermarks",
    "infographic", "typography", "interface", "button", "slide", "banner",
    "label", "labels", "stat", "stats", "metric", "metrics",
)
_V2_GENERIC_MOTIVATION = (
    "हार मत मानो", "कभी हार नहीं मान", "सपने सच होते हैं", "सपने देखो",
    "मेहनत का फल", "मेहनत से सब कुछ", "प्रेरणा", "प्रेरित", "जीवन का सबक",
    "आज ही शुरू करो", "never give up", "follow your dreams",
    "believe in yourself", "hard work pays", "motivation", "inspirational",
)
_V2_GIBBERISH_TOKENS = ("immer", "asdf", "qwerty", "lorem", "ipsum", "xyz")
_V2_GENDER_MISMATCHES: tuple[tuple[str, str], ...] = (
    (r"(?:राजा|लड़का|बेटा|आदमी|पुरुष|शेर)[^।!?]{0,40}\bथी\b", "masculine subject with feminine verb"),
    (r"(?:रानी|लड़की|बेटी|स्त्री|बकरी)[^।!?]{0,40}\bथा\b", "feminine subject with masculine verb"),
)
_V2_HOOK_RESOLUTION = (
    "क्योंकि", "इसलिए", "सच", "पता चला", "मिला", "निकला", "वजह", "जवाब",
    "कारण", "समझ", "खुला", "बाहर", "because", "reason", "answer", "truth",
)
_V2_BANNED_NEWSREADER_PHRASES = (
    "अंतरिक्ष के इस आधुनिक युग में",
    "प्रायोगिक संचार उपग्रह",
    "एंटेना परीक्षण",
    "धातु रहित",
    "शक्तिशाली रॉकेट द्वारा",
    "सफलतापूर्वक भेजा गया",
    "परिणामस्वरूप",
    "हवाई जहाज जैसी तकनीक",
    "परीक्षण",
    "अनूठा",
)
_V2_BANNED_NEWSREADER_PATTERNS = (
    re.compile(r"द्वारा\s+.{0,40}?किया\s+गया"),
)
_V2_NON_MAGNETIC_EQUIPMENT_PATTERNS = (
    re.compile(r"बिना\s+चुंबकीय\s+असर\s+वाले\s+(?:उपकरण|यंत्र|मशीन|डिवाइस|एंटेना|सैटेलाइट|सिस्टम)"),
    re.compile(r"चुंबकीय\s+असर\s+रहित\s+(?:उपकरण|यंत्र|मशीन|डिवाइस|एंटेना|सैटेलाइट|सिस्टम)"),
    re.compile(r"गैर\s*-?\s*चुंबकीय\s+(?:उपकरण|यंत्र|मशीन|डिवाइस|एंटेना|सैटेलाइट|सिस्टम)"),
)
_V2_ADJACENT_REPEAT_MIN_CHARS = 18
_V2_HINDI_MATRAS = re.compile(r"[\u093e-\u094c\u094d\u093c\u0902\u0903\u094e-\u0951]")
# Function-word / generic stems that legitimately recur in adjacent lines.
_V2_STEM_STOPWORDS = frozenset({
    "यह", "इस", "उस", "जो", "का", "के", "की", "कौन", "कैस", "कहाँ", "कब", "ही", "भी",
    "तो", "और", "या", "पर", "में", "से", "को", "ने", "वाल", "लिए", "कर", "हुआ", "हुई",
    "हुए", "था", "थी", "थे", "है", "हैं", "ना", "नहीं", "एक", "दो", "दोन", "दिन", "रात",
    "बाद", "पहल", "जब", "तब", "जिस", "सिर्फ", "बिल्कुल", "इसे", "उसे", "इन", "उन",
    "अपन", "सभी", "कोई", "कुछ", "किसी", "बना", "दिया", "लिया", "आया", "गया", "चल",
    "रह", "हो", "होग", "लेकिन", "क्योंकि", "इसलिए", "जैस", "जहाँ", "साथ", "बीच",
    "ऊपर", "नीचे", "आगे", "पीछे", "भीतर", "बाहर", "पूर", "नय", "पुरान", "छोट", "बड़",
    "साधारण", "विशेष", "खास", "तय", "रख", "मिल", "चाहिए", "रुपय", "पैस", "किराया",
    "इसक", "उसक", "जिसक", "उनक", "इनक", "अपन", "जिन", "इसी", "उसी", "खुद",
    "دो", "भारत", "भारतीय", "शॉर्ट्स", "कहानी", "रहस्य",
})
# Descriptive roots that should never be reused in back-to-back lines.
_V2_REPETITION_PRONE_STEMS = frozenset({
    "अनोख", "अलग", "साधारण", "अजीब", "चमत्कार", "जुगाड़", "जुगाड", "दिक्कत",
    "रहस्य", "सवाल", "जवाब", "मशीन", "उपकरण", "तरीक", "रास्त", "परेशान",
})


def _v2_hindi_stem(token: str) -> str:
    """Strip Devanagari vowel signs/matras to a consonant stem (अनोखा/अनोखे → अनख)."""
    text = re.sub(r"[^\u0900-\u097f]", "", str(token or "")).lower()
    if not text:
        return ""
    return _V2_HINDI_MATRAS.sub("", text)


def _v2_adjacent_stem_repeats(scene_texts: list[str]) -> list[str]:
    """Catch adjacent-line repetition across Hindi inflections (e.g. अनोखा → अनोखे)."""
    failures: list[str] = []
    lines: list[list[tuple[str, str]]] = []
    stop_stems = {_v2_hindi_stem(word) for word in _V2_STEM_STOPWORDS}
    prone_stems = {_v2_hindi_stem(word) for word in _V2_REPETITION_PRONE_STEMS}
    for text in scene_texts:
        pairs: list[tuple[str, str]] = []
        for token in str(text or "").split():
            stem = _v2_hindi_stem(token)
            if len(stem) >= 3 and stem not in stop_stems:
                surface = re.sub(r"[^\u0900-\u097f]", "", token).lower()
                pairs.append((stem, surface))
        lines.append(pairs)
    for i in range(len(lines) - 1):
        first, second = lines[i], lines[i + 1]
        if not first or not second:
            continue
        forms_a: dict[str, set[str]] = {}
        forms_b: dict[str, set[str]] = {}
        for stem, surface in first:
            forms_a.setdefault(stem, set()).add(surface)
        for stem, surface in second:
            forms_b.setdefault(stem, set()).add(surface)
        shared = set(forms_a) & set(forms_b)
        # Only repetition-prone descriptive stems are rejected across inflections;
        # legitimate topic words (e.g. नियम / नियमों) may recur naturally.
        flagged = sorted(
            stem for stem in shared
            if stem in prone_stems and forms_a[stem] != forms_b[stem]
        )
        if flagged:
            failures.append(
                f"adjacent scene lines repeat the same Hindi stem ({', '.join(flagged)}) "
                f"(scene {i + 1}-{i + 2})"
            )
            continue
        stems_a = [stem for stem, _ in first]
        stems_b = [stem for stem, _ in second]
        for j in range(len(stems_a) - 1):
            if any(stems_a[j : j + 2] == stems_b[k : k + 2] for k in range(len(stems_b) - 1)):
                failures.append(
                    f"adjacent scene lines repeat the same stem phrase (scene {i + 1}-{i + 2})"
                )
                break
    return failures
# Full 1-100 Hindi number-word ↔ digit map (plus scales and fractions).
# Both spellings are evaluated against the same allowed quantity values so a
# grounded `14` in the fact packet accepts `चौदह` in the Hindi script, and vice versa.
_V2_HINDI_NUMBER_WORDS = tuple(sorted(
    set(_V2_NUM_WORDS) | set(_V2_NUM_SCALES)
    | {"अरब", "दर्जन", "हाफ", "डबल", "ट्रिपल"},
    key=len, reverse=True,
))
_V2_HINDI_DATE_WORDS = (
    "जनवरी", "फरवरी", "मार्च", "अप्रैल", "जून", "जुलाई", "अगस्त",
    "सितंबर", "सितम्बर", "अक्टूबर", "नवंबर", "नवम्बर", "दिसंबर", "दिसम्बर",
)


def v2_hard_failures(package: dict[str, Any], fact_packet: dict[str, Any]) -> list[str]:
    """Deterministic V2 rejections. An empty list means no hard failure."""
    failures: list[str] = []

    def fail(message: str) -> None:
        if message not in failures:
            failures.append(message)

    if not isinstance(package, dict):
        return ["package is not a JSON object"]
    scenes = package.get("scenes")
    if not isinstance(scenes, list):
        scenes = []
        fail("scenes must be a list of exactly 6 shots")
    if len(scenes) != 6:
        fail(f"scene count {len(scenes)} is not exactly 6")

    scene_texts = [
        " ".join(str(scene.get("text") or "").split())
        for scene in scenes
        if isinstance(scene, dict)
    ]
    script = " ".join(str(package.get("script") or "").split())
    if not script:
        script = " ".join(scene_texts).strip()
    if script != " ".join(scene_texts).strip():
        fail("script does not match the six scene texts")
    if package.get("fallback"):
        fail("fallback scripts are prohibited")
    dev_words = [word for word in script.split() if _DEVANAGARI_RE.search(word)]
    if not (V2_HARD_WORD_MIN <= len(dev_words) <= V2_HARD_WORD_MAX):
        fail(
            f"spoken Devanagari word count {len(dev_words)} is outside "
            f"{V2_HARD_WORD_MIN}-{V2_HARD_WORD_MAX}"
        )

    hook_line = str(package.get("hook_line") or "").strip()
    if not hook_line and scene_texts:
        hook_line = " ".join(re.split(r"[।!?\n]", scene_texts[0], maxsplit=1)[0].split())
    headline = str(package.get("hook_headline") or "").strip()
    if not headline or sanitize_hook_headline(
        headline, fact_packet, script_text=script
    ) != headline:
        fail("hook_headline must be a 3–5 word Devanagari badge grounded in approved facts")
    hook_line_words = [word for word in hook_line.split() if _DEVANAGARI_RE.search(word)]
    if not (V2_HOOK_LINE_MIN_WORDS <= len(hook_line_words) <= V2_HOOK_LINE_MAX_WORDS):
        fail(
            f"hook Line 1 has {len(hook_line_words)} words, needs "
            f"{V2_HOOK_LINE_MIN_WORDS}-{V2_HOOK_LINE_MAX_WORDS} punchy words"
        )

    approved = _v2_claim_id_set(fact_packet)
    cited_any = False
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            fail(f"scene {index + 1} is not an object")
            continue
        for field in ("text", "claim_ids", "visual_prompt", "motion", "sfx_cue"):
            if field not in scene:
                fail(f"scene {index + 1} is missing {field}")
        ids = _v2_scene_claim_ids(scene)
        if not ids:
            fail(f"scene {index + 1} has no approved claim ids")
        if ids:
            cited_any = True
        for claim_id in ids:
            if claim_id not in approved:
                fail(f"scene {index + 1} cites unapproved claim id {claim_id}")
        motion = str(scene.get("motion") or "").strip().lower()
        if motion not in _V2_VISUAL_MOTIONS:
            fail(f"scene {index + 1} has invalid motion {motion or '(empty)'}")
        cue = str(scene.get("sfx_cue") or "").strip().lower()
        if cue not in _V2_VISUAL_SFX:
            fail(f"scene {index + 1} has invalid sfx_cue {cue or '(empty)'}")
        visual = str(scene.get("visual_prompt") or "")
        visual = re.sub(r"\b(?:no|without)\s+(?:text|charts?|graphs?|cards?|ui|logos?|watermarks?|captions?|subtitles?)\b", "", visual, flags=re.I)
        for term in _V2_FORBIDDEN_VISUAL_TERMS:
            if re.search(rf"\b{re.escape(term)}\b", visual, flags=re.I):
                fail(f"scene {index + 1} visual_prompt requests forbidden {term!r}")
                break
    if not cited_any:
        fail("no approved claim id is cited by any scene")

    full_text = " ".join(scene_texts) or script
    has_unsupported, unsupported_reasons = _v2_has_unsupported_number_or_fact(full_text, fact_packet)
    for reason in unsupported_reasons:
        fail(reason)

    if re.search(r"[A-Za-z]", full_text):
        fail("spoken text contains Latin/romanized words")
    for token in _V2_GIBBERISH_TOKENS:
        if re.search(rf"\b{re.escape(token)}\b", full_text, flags=re.I):
            fail(f"gibberish token {token!r} in spoken text")
    if re.search(r"\b(\S+)\s+\1\s+\1\b", full_text, flags=re.I):
        fail("repeated-word gibberish in spoken text")
    for pattern, label in _V2_GENDER_MISMATCHES:
        if re.search(pattern, full_text):
            fail(f"broken gender agreement: {label}")
    for phrase in _V2_GENERIC_MOTIVATION:
        if phrase in full_text.lower():
            fail(f"generic motivation phrase {phrase!r}")
    for phrase in _V2_BANNED_NEWSREADER_PHRASES:
        if phrase in full_text:
            fail(f"banned newsreader phrase {phrase!r}")
    for pattern in _V2_BANNED_NEWSREADER_PATTERNS:
        if pattern.search(full_text):
            fail(f"banned newsreader pattern {pattern.pattern!r}")

    if _v2_story_mentions_magnetic_setting(fact_packet):
        for pattern in _V2_NON_MAGNETIC_EQUIPMENT_PATTERNS:
            if pattern.search(full_text):
                fail("non-magnetic setting miswritten as non-magnetic equipment")

    if _v2_story_allows_150(fact_packet) and "एक सौ पचास" in full_text:
        fail("use spoken 'डेढ़ सौ' when 150 is allowed (avoid 'एक सौ पचास')")

    # Adjacent-line repetition: same normalized line or long shared phrase.
    norm_lines = [re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE).strip() for t in scene_texts if t.strip()]
    norm_lines = [re.sub(r"\s+", " ", t).lower() for t in norm_lines]
    for i in range(len(norm_lines) - 1):
        a, b = norm_lines[i], norm_lines[i + 1]
        if not a or not b:
            continue
        if a == b:
            fail(f"adjacent scene lines repeat exactly (scene {i + 1}-{i + 2})")
            break
        # shared trailing/contained phrase of meaningful length
        min_len = min(len(a), len(b))
        if min_len >= _V2_ADJACENT_REPEAT_MIN_CHARS:
            # check longest common suffix/prefix-like overlap by simple containment of a long chunk
            chunk = a[-_V2_ADJACENT_REPEAT_MIN_CHARS:] if len(a) >= _V2_ADJACENT_REPEAT_MIN_CHARS else a
            if len(chunk) >= _V2_ADJACENT_REPEAT_MIN_CHARS and chunk in b:
                fail(f"adjacent scene lines repeat same phrase (scene {i + 1}-{i + 2})")
                break
            chunk2 = b[-_V2_ADJACENT_REPEAT_MIN_CHARS:] if len(b) >= _V2_ADJACENT_REPEAT_MIN_CHARS else b
            if len(chunk2) >= _V2_ADJACENT_REPEAT_MIN_CHARS and chunk2 in a:
                fail(f"adjacent scene lines repeat same phrase (scene {i + 1}-{i + 2})")
                break
    for reason in _v2_adjacent_stem_repeats(scene_texts):
        fail(reason)

    hook = scene_texts[0] if scene_texts else ""
    if "क्या आप जानते हैं" in hook or "दोस्तों" in hook:
        fail("hook uses a banned generic opener")
    payoff = " ".join(scene_texts[-2:]) if len(scene_texts) >= 2 else full_text
    final_shot = scene_texts[-1].strip() if scene_texts else ""
    final_words = [w for w in final_shot.split() if _DEVANAGARI_RE.search(w)]
    if "?" in final_shot and not _V2_BINARY_CTA_RE.search(final_shot):
        # Allow a short natural topic-specific CTA/question; reject long vague hooks.
        if len(final_words) > 8:
            fail("final shot ends on an unanswered question (vague; use a crisp CTA or verified payoff line)")
    if ("?" in hook or "?" in (script.split("।")[0] if "।" in script else script[:120])) and len(payoff.strip()) < 12:
        fail("hook is never answered by the payoff")
    return failures


def _validate_v2_package(package: dict[str, Any], fact_packet: dict[str, Any]) -> dict[str, Any]:
    problems = v2_hard_failures(package, fact_packet)
    if problems:
        raise ValueError("Invalid V2 package: " + "; ".join(problems))
    return package


def _curated_three_fact_packet(fact_packet: Any) -> bool:
    """True only for an explicitly marked curated story-bank 3-fact packet."""
    if not isinstance(fact_packet, dict) or fact_packet.get("curated_three_fact") is not True:
        return False
    facts = fact_packet.get("facts") or []
    return len(facts) == 3 and all(isinstance(f, dict) and f.get("statement") for f in facts)


def _v2_repair_final_vague_question(
    package: dict[str, Any], fact_packet: dict[str, Any]
) -> dict[str, Any] | None:
    """Deterministic scene-6-only repair when a trailing vague '?' is the sole defect.

    Drops the trailing unanswered question while keeping the verified payoff
    line(s). Never rewrites scenes 1–5 and never returns an unvalidated package.
    """
    if not isinstance(package, dict):
        return None
    failures = v2_hard_failures(package, fact_packet)
    if not failures or any(
        "final shot ends on an unanswered question" not in str(item)
        for item in failures
    ):
        return None
    scenes = package.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != 6:
        return None
    last = scenes[5]
    if not isinstance(last, dict):
        return None
    unsupported, _reasons = _v2_has_unsupported_number_or_fact(
        str(package.get("script") or ""), fact_packet
    )
    if unsupported:
        return None
    word_count = _v2_script_word_count(package)
    if not V2_HARD_WORD_MIN <= word_count <= V2_HARD_WORD_MAX:
        return None
    original = " ".join(str(last.get("text") or "").split())
    parts = [part.strip() for part in re.split(r"(?<=[।!?])\s+|\n+", original) if part.strip()]
    kept = [
        part for part in parts
        if "?" not in part or _V2_BINARY_CTA_RE.search(part)
    ]
    if not kept and parts:
        # No preceding payoff sentence: trim the trailing question clause only.
        head = re.split(r"\s*[?]", parts[-1], 1)[0].strip()
        head = re.sub(r"[,:]?\s*(?:क्या|क्या आपने|क्या तुमने|सच या)[^।!?]*$", "", head).strip()
        if head:
            kept = [head.rstrip(", :") + "।"]
    if not kept:
        return None
    new_text = " ".join(kept)
    if new_text == original:
        return None
    fixed = dict(package)
    fixed_scenes = [dict(scene) if isinstance(scene, dict) else scene for scene in scenes]
    fixed_scenes[5]["text"] = new_text
    fixed["scenes"] = fixed_scenes
    fixed["script"] = " ".join(
        str(scene.get("text") or "") for scene in fixed_scenes if isinstance(scene, dict)
    )
    fixed["number_math_overlay"] = _v2_number_math_overlay(fixed, fact_packet)
    fixed["final_shot_repaired"] = "dropped_trailing_vague_question"
    try:
        return _validate_v2_package(fixed, fact_packet)
    except ValueError:
        return None


def _v2_script_word_count(package: dict[str, Any]) -> int:
    script = str(package.get("script") or "") if isinstance(package, dict) else ""
    return len([word for word in script.split() if _DEVANAGARI_RE.search(word)])


def _v2_number_math_overlay(
    package: dict[str, Any], fact_packet: dict[str, Any]
) -> str:
    """Flag number/math Shorts for a deterministic ASS animated text plate.

    Uses only already-approved quantities from the script/hook; makes zero
    extra LLM or image calls. Scenes with a numeric or multiplier claim in the
    hook or multiple approved numbers get a crisp frame-0 numeric badge instead
    of asking FLUX to render illegible text.
    """
    if not isinstance(package, dict):
        return ""
    script = " ".join(str(package.get("script") or "").split())
    hook = " ".join(str(package.get("hook_line") or "").split())
    if not hook and isinstance(package.get("scenes"), list) and package["scenes"]:
        first = package["scenes"][0]
        if isinstance(first, dict):
            hook = " ".join(str(first.get("text") or "").splitlines()[0].split())
    normalized = re.sub(
        r"(?<=\d),(?=\d{3}(?!\d))", "",
        script.translate(_DEVANAGARI_DIGITS),
    )
    hook = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", hook.translate(_DEVANAGARI_DIGITS))
    allowed, allowed_pairs = _v2_allowed_quantities(
        fact_packet if isinstance(fact_packet, dict) else {}
    )
    matches = [m.group(0).strip() for m in _V2_DIGIT_QUANTITY_RE.finditer(normalized)]
    supported: list[str] = []
    for token in matches:
        parsed = _v2_parse_quantity(token)
        if parsed and (parsed in allowed_pairs or (not parsed[1] and parsed[0] in allowed)):
            if token not in supported:
                supported.append(token)
    if not supported:
        return ""
    hook_has_number = bool(_V2_DIGIT_QUANTITY_RE.search(hook)) or any(
        word in set(_V2_NUM_WORDS) | set(_V2_NUM_SCALES)
        for word in _V2_QUANTITY_TOKEN_RE.findall(hook.lower())
    )
    has_unit = any(
        _v2_parse_quantity(token) and _v2_parse_quantity(token)[1]
        for token in supported
    )
    if not (hook_has_number or len(supported) >= 2 or has_unit):
        return ""
    return " · ".join(supported[:2])[:26]


_V2_WORD_REPAIR_SYSTEM_PROMPT = """You are a Hindi copy editor for Klipr.
Return STRICT JSON only: {"texts":["...","...","...","...","...","..."]}.
Rewrite the six supplied Devanagari Hindi scene texts so the total is 48–60 Devanagari words (target ~54, 8–10 per shot, safety margin inside 46-62, ~19–24s spoken). Keep the same story order, the same facts, every supported month/date/year and the opening anomaly.
Line 1 of shot 1 must be 7–11 punchy spoken Hindi words stating the shocking anomaly/conflict directly (no location preamble, no vague question). End on a concrete payoff followed by a crisp verified payoff/consequence line (or a short natural topic-specific CTA question when it fits).
Do NOT introduce any new number, rupee amount, date, or Hindi number word that is not listed in allowed_quantities. Trim/replace phrasing instead of expanding.
Each text must be pure spoken bolchal Hindi only: short punchy lines, no claim IDs, no brackets, no [claims:...] annotations, no English, no romanization. Avoid newsreader/cliché phrases. Never repeat the same phrase in adjacent lines. Follow any story-specific rules supplied in the fact packet section only when they apply to THIS story."""


_V2_QA_REPAIR_SYSTEM_PROMPT = """You are a Hindi script editor for Klipr.
Return STRICT JSON only: {"texts":["...","...","...","...","...","..."]}.
Rewrite ONLY the six supplied Devanagari Hindi scene texts. Fix ONLY the flagged issues; preserve all passing lines and claim citations. Keep the same story order, the same approved facts, every supported month/date/year and the same visual beats. Fix broken gender agreement, weak hooks, unsupported claims, newsreader/textbook Hindi, repetition, and flat chronological endings.
Do NOT introduce any new number, rupee amount, date, or Hindi number word that is not listed in allowed_quantities. Trim/replace phrasing instead of expanding — keep total spoken Devanagari words between 48 and 60 (safety margin inside 46-62, ~19–24s).
Use punchy 5–9 word lines where natural. Prefer spoken words like "सैटेलाइट", "टेस्ट", "सिग्नल", "लॉन्च", "दिक्कत", "पता चला" when context fits.
BANNED: "अंतरिक्ष के इस आधुनिक युग में", "शक्तिशाली रॉकेट द्वारा", "सफलतापूर्वक भेजा गया", "परिणामस्वरूप", "द्वारा ... किया गया".
NEVER add or demand a new percentage, statistic, count, cost, or quantity outside allowed_quantities; IGNORE any reviewer suggestion to invent one (e.g. "cut time by X%"). Keep total spoken Devanagari words 48–60 (hard margin 46–62).
Follow any story-specific rules supplied in the fact packet section only when they apply to THIS story. Never repeat the same phrase in adjacent lines.
Each text must be pure spoken Hindi only: no claim IDs, no brackets, no [claims:...] annotations, no English, no romanization. Line 1 of shot 1 must be 7–11 punchy words stating the anomaly directly — never open with "क्या आप जानते हैं", "क्या आपने कभी सोचा है", "दोस्तों", "एक ऐसा अनोखा इलाका है" or a vague philosophical question. End with a concrete payoff using only an allowed quantity from the fact packet (never invent), then a crisp verified payoff/consequence line (or a short natural topic-specific CTA question when it fits)."""


def _v2_repair_texts(
    package: dict[str, Any],
    config: Config,
    feedback: str,
    fact_packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Targeted QA repair: rewrite only spoken text, never facts or claim IDs."""
    scenes = package.get("scenes") or []
    prompt = (
        "STRICT QA FEEDBACK\n"
        + truncate(str(feedback), 1200)
        + "\n\nCURRENT SIX SCENE TEXTS (in order):\n"
        + "\n".join(
            f"{index + 1}. {str(scene.get('text') or '')} "
            f"[claims: {', '.join(_v2_scene_claim_ids(scene)) or 'none'}]"
            for index, scene in enumerate(scenes)
            if isinstance(scene, dict)
        )
        + "\n\n"
        + _v2_fact_text(fact_packet or package.get("fact_packet") or {})
        + "\n\nReturn only the corrected six texts as JSON. Total 48-60 words (target ~54, safety margin inside 46-62, ~19-24s). Line 1 of shot 1 must be 7-11 punchy words stating the anomaly directly (no preamble). Preserve every supported date/month/year and allowed quantity exactly; introduce no new number, month, date, year, entity, mechanism or causal claim. Do NOT introduce any new number, rupee amount, date, or Hindi number word that is not listed in allowed_quantities. IGNORE any reviewer suggestion to add a percentage, statistic, count, or number outside allowed_quantities (e.g. 'cut delivery time by X%'); use a concrete non-numeric payoff grounded in the approved claims instead. Trim/replace phrasing instead of expanding. End with a concrete payoff using only an allowed quantity from the fact packet, then a crisp verified payoff/consequence line (or a short natural topic-specific CTA question when it fits)."
    )
    data, _model = _v2_failover_json(
        _V2_QA_REPAIR_SYSTEM_PROMPT, prompt, config, max_tokens=1800
    )
    if not isinstance(data, dict) or not isinstance(data.get("texts"), list):
        raise RuntimeError("V2 QA text repair returned no texts")
    texts = [" ".join(str(value or "").split()) for value in data["texts"][:6]]
    if len(texts) != 6 or any(not text for text in texts):
        raise RuntimeError("V2 QA text repair did not return six texts")
    fixed = dict(package)
    fixed_scenes = []
    for scene, text in zip(scenes, texts):
        item = dict(scene)
        item["text"] = text
        fixed_scenes.append(item)
    fixed["scenes"] = fixed_scenes
    fixed["script"] = " ".join(texts)
    fixed["number_math_overlay"] = _v2_number_math_overlay(
        fixed, fact_packet or package.get("fact_packet") or {}
    )
    return fixed


def _v2_repair_word_count(
    package: dict[str, Any],
    config: Config,
    feedback: str | None,
    fact_packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ask the approved writer to re-budget its own six texts to ~54 words (19–24s)."""
    scenes = package.get("scenes") or []
    fp = fact_packet or package.get("fact_packet") or {}
    prompt = (
        "CURRENT SIX SCENE TEXTS (in order):\n"
        + "\n".join(
            f"{index + 1}. {str(scene.get('text') or '')} "
            f"[claims: {', '.join(_v2_scene_claim_ids(scene)) or 'none'}]"
            for index, scene in enumerate(scenes)
            if isinstance(scene, dict)
        )
        + "\n\n"
        + _v2_fact_text(fp)
        + "\n\nEach returned text must be ~9 Devanagari words (total 48–60, target ~54, ~19–24s spoken). "
        "Line 1 of shot 1 must be 7–11 punchy words stating the anomaly directly; close with a crisp verified payoff/consequence line (or short natural CTA question). "
        "Keep the meaning and claim IDs unchanged. Return only the JSON object. "
        "Do NOT introduce any new number, rupee amount, date, or Hindi number word that is not listed in allowed_quantities. "
        "Trim/replace phrasing instead of expanding — keep total spoken Devanagari words between 48 and 60 (safety margin inside 46-62)."
    )
    if feedback:
        prompt += "\nStrict QA also said: " + truncate(str(feedback), 500)

    data, _model = _v2_failover_json(
        _V2_WORD_REPAIR_SYSTEM_PROMPT, prompt, config, max_tokens=1800
    )
    if not isinstance(data, dict) or not isinstance(data.get("texts"), list):
        raise RuntimeError("V2 word-count repair returned no texts")

    texts = [" ".join(str(value or "").split()) for value in data["texts"][:6]]
    if len(texts) != 6 or any(not text for text in texts):
        raise RuntimeError("V2 word-count repair did not return six texts")
    fixed = dict(package)
    fixed_scenes = []
    for scene, text in zip(scenes, texts):
        item = dict(scene)
        item["text"] = text
        fixed_scenes.append(item)
    fixed["scenes"] = fixed_scenes
    fixed["script"] = " ".join(texts)
    fixed["number_math_overlay"] = _v2_number_math_overlay(
        fixed, fact_packet or package.get("fact_packet") or {}
    )
    return fixed


def generate_v2_package(
    idea: dict[str, Any],
    fact_packet: dict[str, Any],
    niche: str = "general",
    config: Config = CFG,
    brain_context: dict[str, Any] | None = None,
    feedback: str | None = None,
    previous_package: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a grounded V2 cinematic script. No template writer is ever used."""
    idea = idea if isinstance(idea, dict) else {}
    fact_packet = fact_packet if isinstance(fact_packet, dict) else {}

    if feedback and isinstance(previous_package, dict) and previous_package:
        repaired = _v2_repair_texts(previous_package, config, feedback, fact_packet)
        repaired["writer_model"] = str(
            previous_package.get("writer_model") or V2_WRITER_MODEL
        )
        try:
            return _validate_v2_package(repaired, fact_packet)
        except ValueError as exc:
            if "word count" not in str(exc):
                raise
            repaired = _v2_repair_word_count(repaired, config, feedback, fact_packet)
            repaired["writer_model"] = str(
                previous_package.get("writer_model") or V2_WRITER_MODEL
            )
            return _validate_v2_package(repaired, fact_packet)

    def write(writer_feedback: str | None) -> tuple[dict[str, Any], str]:
        prompt = _v2_writer_prompt(
            idea, fact_packet, niche or "general", brain_context, writer_feedback
        )
        return _v2_failover_json(
            V2_WRITER_SYSTEM_PROMPT, prompt, config, max_tokens=2400
        )

    data, writer_model = write(feedback)
    package = _v2_normalize(data, idea, fact_packet)
    package["writer_model"] = writer_model
    try:
        return _validate_v2_package(package, fact_packet)
    except ValueError as exc:
        repaired_question = _v2_repair_final_vague_question(package, fact_packet)
        if repaired_question is not None:
            log.warning("V2 repaired trailing vague question on scene 6 only")
            return repaired_question
        if "word count" not in str(exc):
            raise
        count = _v2_script_word_count(package)
        repair = (
            f"Previous draft had {count} Devanagari words; the required range is "
            "48–60 (target ~54, ~19–24s spoken). Keep all six scenes, the same "
            "approved claim IDs and the same story, but rewrite every scene text "
            "to land on 48–60 words total, with Line 1 stating the anomaly in "
            "7–11 words and a crisp binary comment question at the end. "
            "The script must equal the six scene texts joined with single spaces."
        )
        combined = f"{truncate(str(feedback), 600)} {repair}" if feedback else repair
        package = _v2_repair_word_count(package, config, combined, fact_packet)
        package["writer_model"] = writer_model
        try:
            return _validate_v2_package(package, fact_packet)
        except ValueError:
            repaired_question = _v2_repair_final_vague_question(package, fact_packet)
            if repaired_question is not None:
                repaired_question["writer_model"] = writer_model
                log.warning("V2 repaired trailing vague question on scene 6 only")
                return repaired_question
            raise


def _v2_qa_pending() -> dict[str, Any]:
    return {
        "status": "qa_pending",
        "passed": False,
        "score": 0,
        "breakdown": {},
        "grounding": 0,
        "has_unsupported_number_or_fact": False,
        "reviewer_model": "",
        "qa_mode": "pending",
        "reason": "approved QA reviewers unavailable",
        "issues": [],
        "grounding_note": "",
        "hard_failures": [],
        "qa_warnings": [],
        "source": "pending",
    }


def _v2_score_breakdown(data: dict[str, Any]) -> dict[str, int]:
    scores = data.get("scores") if isinstance(data.get("scores"), dict) else data
    spec: tuple[tuple[str, tuple[str, ...], int], ...] = (
        ("hook", ("hook", "hook_strength", "hook_score"), 15),
        ("incident", ("incident", "incident_stakes", "stakes"), 15),
        ("factual_grounding", ("factual_grounding", "grounding", "factual"), 25),
        ("spoken_hindi_grammar", ("spoken_hindi_grammar", "grammar", "hindi_grammar"), 20),
        ("visual_potential", ("visual_potential", "visual", "visuals"), 10),
        ("payoff", ("payoff", "payoff_strength"), 15),
    )
    breakdown: dict[str, int] = {}
    for key, aliases, cap in spec:
        value = 0
        for alias in aliases:
            if alias in scores:
                try:
                    value = int(round(float(scores[alias])))
                except (TypeError, ValueError):
                    value = 0
                break
        breakdown[key] = int(clamp(value, 0, cap))
    return breakdown


def _v2_qa_prompt(package: dict[str, Any], fact_packet: dict[str, Any]) -> str:
    script = str(package.get("script") or "") if isinstance(package, dict) else ""
    scenes = package.get("scenes") if isinstance(package, dict) else None
    visuals = (
        "\n".join(
            f"- {str(scene.get('text') or '')} [claims: "
            f"{', '.join(_v2_scene_claim_ids(scene)) or 'none'}] "
            f"[visual: {str(scene.get('visual_prompt') or '')}]"
            for scene in scenes
            if isinstance(scene, dict)
        )
        if isinstance(scenes, list)
        else "(no scenes)"
    )
    return (
        "V2 PACKAGE UNDER REVIEW\n"
        f"Title: {truncate(str(package.get('title') or ''), 200) if isinstance(package, dict) else ''}\n"
        f"Script: {truncate(script, 2600)}\n\n"
        f"SHOTS\n{visuals}\n\n"
        f"{_v2_fact_text(fact_packet)}\n\n"
        "Each shot's claim IDs are listed separately in brackets; judge grounding "
        "from those citations. Do not require the ID to appear inside spoken text.\n"
        "Return only the strict six-dimension JSON schema. Do not call any other tool "
        "and do not write a new script."
    )


def _v2_qa_failover_or_pending(
    messages: list[dict[str, str]], config: Config
) -> tuple[dict[str, Any], str, str] | dict[str, Any]:
    """Last-resort QA failover to env-gated providers, else ``qa_pending``."""
    optional = _v2_optional_provider_failover(messages, config, max_tokens=1800)
    if optional is not None:
        data, model, mode = optional
        return data, model, mode
    return _v2_qa_pending()


def score_v2_quality(
    package: dict[str, Any], fact_packet: dict[str, Any], config: Config = CFG
) -> dict[str, Any]:
    """Independent V2 QA. No heuristic scorer and no legacy score_quality fallback."""
    hard = v2_hard_failures(package, fact_packet)
    messages = [
        {"role": "system", "content": V2_QA_SYSTEM_PROMPT},
        {"role": "user", "content": _v2_qa_prompt(package, fact_packet)},
    ]
    data: dict[str, Any] | None = None
    reviewer_model = ""
    qa_mode = ""

    if _clean_value(getattr(config, "groq_api_key", "")):
        groq_schema = {"type": "object", "additionalProperties": False,
            "properties": {**{key: {"type": "integer"} for key in (
                "hook", "incident", "factual_grounding", "spoken_hindi_grammar",
                "visual_potential", "payoff")},
                "has_unsupported_number_or_fact": {"type": "boolean"},
                "reason": {"type": "string"},
                "hard_failures": {"type": "array", "items": {"type": "string"}}},
            "required": ["hook", "incident", "factual_grounding", "spoken_hindi_grammar",
                         "visual_potential", "payoff", "has_unsupported_number_or_fact", "reason", "hard_failures"]}
        groq_exc: Exception | None = None
        for attempt in range(2):
            try:
                data = _groq_v2_chat(
                    messages, config, model=V2_REVIEWER_MODEL,
                    temperature=0.0, max_tokens=1800,
                    schema=groq_schema,
                )
                reviewer_model = V2_REVIEWER_MODEL
                qa_mode = "groq"
                groq_exc = None
                break
            except _GroqUnavailable as exc:
                groq_exc = exc
                log.warning("V2 Groq QA unavailable (%s) — trying approved Cloudflare backup", exc)
                data = None
                break
            except Exception as exc:
                groq_exc = exc
                data = None
                if attempt == 0:
                    log.warning("V2 Groq QA parse/call failed (%s) — retrying once", exc)
                    continue
                log.warning("V2 Groq QA parse/call failed after retry (%s) — trying Cloudflare backup", exc)
        if data is None and not isinstance(groq_exc, _GroqUnavailable):
            # Malformed/unparseable primary response after one retry: use backup reviewer.
            try:
                data = _cloudflare_v2_chat(messages, config)
                reviewer_model = V2_QA_BACKUP_MODEL
                qa_mode = "cloudflare_backup"
            except Exception as exc:
                log.warning("V2 Cloudflare QA backup failed after Groq parse error (%s)", exc)
                fallback = _v2_qa_failover_or_pending(messages, config)
                if isinstance(fallback, dict):
                    return fallback
                data, reviewer_model, qa_mode = fallback
    else:
        # The backup is allowed only after an actual Groq 429/503, not when
        # Groq was never configured in the first place.
        fallback = _v2_qa_failover_or_pending(messages, config)
        if isinstance(fallback, dict):
            return fallback
        data, reviewer_model, qa_mode = fallback

    if data is None:
        try:
            data = _cloudflare_v2_chat(messages, config)
            reviewer_model = V2_QA_BACKUP_MODEL
            qa_mode = "cloudflare_backup"
        except Exception as exc:
            log.warning("V2 Cloudflare QA backup failed (%s)", exc)
            fallback = _v2_qa_failover_or_pending(messages, config)
            if isinstance(fallback, dict):
                return fallback
            data, reviewer_model, qa_mode = fallback

    if not isinstance(data.get("hard_failures"), list):
        return _v2_qa_pending()

    qa_warnings: list[str] = []
    reviewer_hard: list[str] = []
    subjective_re = re.compile(
        r"(repairable\s*:|ending\b.*\b(strong|stronger|weak|flat|punch|punchy|payoff)|"
        r"flat chronological|pacing|style|tone|wording|rewrite note|could be stronger|"
        r"make the final|more dramatic|more engaging|more emotional)",
        re.I,
    )
    safety_re = re.compile(
        r"(unsupported|invented|fabricat|fake|hallucin|wrong number|wrong date|"
        r"unapproved claim|missing (?:hook|fact|claim)|gender|gibberish|newsreader|"
        r"chart|ui card|visual prompt requests forbidden)",
        re.I,
    )
    for item in data["hard_failures"]:
        text = str(item).strip()
        if not text:
            continue
        low = text.lower()
        if low.startswith("repairable:") or (subjective_re.search(text) and not safety_re.search(text)):
            qa_warnings.append(text)
        elif safety_re.search(text):
            reviewer_hard.append(text)
        else:
            # Ambiguous reviewer note: keep as warning when the hard gate passes; do not block on style/wording.
            qa_warnings.append(text)

    hard.extend(reviewer_hard)
    breakdown = _v2_score_breakdown(data)
    total = int(sum(breakdown.values()))
    grounding = int(breakdown["factual_grounding"])

    script = str(package.get("script") or "") if isinstance(package, dict) else ""
    det_unsupported, det_unsupported_reasons = _v2_has_unsupported_number_or_fact(script, fact_packet)
    reviewer_unsupported = bool(data.get("has_unsupported_number_or_fact"))
    has_unsupported_number_or_fact = bool(det_unsupported or reviewer_unsupported)
    if det_unsupported:
        hard.extend(det_unsupported_reasons)
    elif reviewer_unsupported:
        hard.append("reviewer flagged unsupported number or fact")

    # Deterministic content/visual gates (anti-hallucination stays strict).
    full_text = script
    banned_newsreader = [p for p in _V2_BANNED_NEWSREADER_PHRASES if p in full_text]
    banned_newsreader += [p.pattern for p in _V2_BANNED_NEWSREADER_PATTERNS if p.search(full_text)]
    broken_grammar = [label for pattern, label in _V2_GENDER_MISMATCHES if re.search(pattern, full_text)]
    broken_grammar += [f"gibberish:{t}" for t in _V2_GIBBERISH_TOKENS if re.search(rf"\b{re.escape(t)}\b", full_text, flags=re.I)]
    chart_ui_visual = []
    for scene in (package.get("scenes") or []) if isinstance(package, dict) else []:
        if not isinstance(scene, dict):
            continue
        visual = str(scene.get("visual_prompt") or "")
        visual = re.sub(r"\b(?:no|without)\s+(?:text|charts?|graphs?|cards?|ui|logos?|watermarks?|captions?|subtitles?)\b", "", visual, flags=re.I)
        for term in _V2_FORBIDDEN_VISUAL_TERMS:
            if re.search(rf"\b{re.escape(term)}\b", visual, flags=re.I):
                chart_ui_visual.append(term)
                break
    if banned_newsreader:
        hard.append("banned newsreader phrase present")
    if broken_grammar:
        hard.append("broken Hindi grammar/gibberish present")
    if chart_ui_visual:
        hard.append("chart/UI/card visual prompt present")

    # Deduplicate hard failures/warnings.
    deduped: list[str] = []
    seen: set[str] = set()
    for item in hard:
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            deduped.append(s)
    hard = deduped
    warn_deduped: list[str] = []
    warn_seen: set[str] = set()
    for item in qa_warnings:
        s = str(item).strip()
        if s and s not in warn_seen:
            warn_seen.add(s)
            warn_deduped.append(s)
    qa_warnings = warn_deduped

    # Anti-hallucination stays strict (zero unsupported numbers/facts, no hard
    # failures). A cleanly grounded 25/25 script scoring >=75/100 passes with a
    # warning instead of burning repair calls and skipping a valid story.
    grounded_allowance = (
        grounding == 25
        and total >= 75
        and not has_unsupported_number_or_fact
        and not banned_newsreader
        and not broken_grammar
        and not chart_ui_visual
        and not hard
    )
    # Curated 3-fact story-bank rows: weak conflict/payoff (60-79) is a warning
    # in metadata, never a silent skip. Grounding <20 or any unsupported
    # number/fact or other hard failure still blocks.
    curated_relaxed = (
        _curated_three_fact_packet(fact_packet)
        and grounding >= 20
        and not has_unsupported_number_or_fact
        and not hard
    )
    min_total = 60 if curated_relaxed else (75 if grounded_allowance else 80)
    passed = (
        total >= min_total
        and grounding >= 20
        and not has_unsupported_number_or_fact
        and not banned_newsreader
        and not broken_grammar
        and not chart_ui_visual
        and not hard
    )
    if passed and total < 80:
        if curated_relaxed:
            qa_warnings.append(
                f"curated 3-fact story accepted with weak conflict/payoff at {total}/100 "
                f"(grounding {grounding}/25; logged warning, not a skip)"
            )
        else:
            qa_warnings.append(
                f"cleanly grounded 25/25 script accepted under the 75/100 grounded allowance (score {total}/100)"
            )
    reason = " ".join(str(data.get("reason") or data.get("feedback") or "").split())
    reason = reason or "Independent QA review completed"
    issues = [str(x) for x in (data.get("hard_failures") or []) if str(x).strip()]
    if issues:
        reason += " Issues: " + "; ".join(issues[:8])
    if det_unsupported_reasons:
        reason += " Unsupported number/fact: " + "; ".join(det_unsupported_reasons[:8])
    if hard:
        reason += " Hard failures: " + "; ".join(hard[:10])
    if qa_warnings:
        reason += " Warnings: " + "; ".join(qa_warnings[:8])
    if total < min_total:
        reason += f" Total {total}/100 is below the {min_total} gate."
    if grounding < 20:
        reason += f" Factual grounding {grounding}/25 is below 20/25."
    if has_unsupported_number_or_fact:
        reason += " has_unsupported_number_or_fact=true."
    result = {
        "status": "passed" if passed else "failed",
        "passed": passed,
        "score": total,
        "breakdown": breakdown,
        "grounding": grounding,
        "has_unsupported_number_or_fact": has_unsupported_number_or_fact,
        "reviewer_model": reviewer_model,
        "qa_mode": qa_mode,
        "reason": truncate(reason, 900),
        "issues": issues,
        "grounding_note": str(data.get("reason") or data.get("feedback") or ""),
        "hard_failures": hard,
        "qa_warnings": qa_warnings,
        "source": "llm",
    }
    log.info(
        "V2 QA %s %s/100 (grounding %s/25, unsupported=%s, mode %s) issues=%s grounding_note=%s",
        result["status"], total, grounding, has_unsupported_number_or_fact, qa_mode,
        truncate("; ".join(issues) or "(none)", 500),
        truncate(result["grounding_note"] or "(none)", 300),
    )
    if not passed:
        log.warning("V2 QA failed detail: %s", result["reason"])
    return result

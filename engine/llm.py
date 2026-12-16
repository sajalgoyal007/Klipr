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
from dataclasses import dataclass
from typing import Any

import requests

from config import CFG, Config
from hindi import clean_hindi, hindi_caption, hindi_label, is_hindi, spoken_hindi
from utils import clamp, truncate

log = logging.getLogger("klipr.llm")

GROQ_BASE = "https://api.groq.com/openai/v1"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"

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
_PREFERRED_GROQ_MODELS = ("qwen/qwen3.8-27b", "openai/gpt-oss-120b")
_PREFERRED_GEMINI_MODELS = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash-latest")
_DEAD_MODEL_REPLACEMENTS = {
    "llama-3.3-70b-versatile": _RECOMMENDED_LLM_MODEL,
    "llama-3.1-8b-instant": _RECOMMENDED_LLM_MODEL,
    "gemini-3.5-flash-lite": "gemini-2.5-flash",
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
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    response = requests.post(
        endpoint.url, headers=headers, json=payload, timeout=config.llm_timeout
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


# Zero-cost structured explainer used when no LLM is configured for motion mode.
# Every beat maps to one widget and stays family-safe, honest and logical.
_MOTION_FALLBACK_BEATS: tuple[dict[str, Any], ...] = (
    {
        "text": "सिर्फ 20 प्रतिशत लोग अपनी अच्छी शुरुआत को रोज़ निभा पाते हैं।",
        "keywords": "growth analytics dashboard",
        "widget_type": "stat",
        "metric_from": "0%",
        "metric_to": "20%",
        "metric_label": "दर्शक",
        "step_label": "छोटी शुरुआत, बड़ा बदलाव",
        "badge": "मुख्य आँकड़ा",
        "sfx_cue": "pop",
    },
    {
        "text": "पहले ध्यान खींचो, फिर भरोसा बनाओ, और अंत में एक साफ़ कदम बताओ।",
        "keywords": "three step workflow",
        "widget_type": "steps",
        "step_label": "तीन आसान कदम",
        "steps": ["ध्यान खींचो", "भरोसा बनाओ", "साफ़ कदम बताओ"],
        "badge": "कैसे करें",
        "sfx_cue": "click",
    },
    {
        "text": "पुराने तरीके में 10 प्रतिशत नतीजा मिलता था, नए तरीके में 60 प्रतिशत मिलता है।",
        "keywords": "before after comparison",
        "widget_type": "comparison",
        "metric_from": "10%",
        "metric_to": "60%",
        "metric_label": "नतीजा",
        "step_label": "पुराना बनाम नया",
        "badge": "पहले और बाद",
        "sfx_cue": "whoosh",
    },
    {
        "text": "जब शुरुआत साफ हो, तो दर्शक 90 प्रतिशत तक वीडियो पूरा देखते हैं।",
        "keywords": "retention ring metric",
        "widget_type": "metric",
        "metric_from": "0%",
        "metric_to": "90%",
        "metric_label": "जुड़ाव",
        "step_label": "साफ़ शुरुआत का असर",
        "badge": "साबित बात",
        "sfx_cue": "pop",
    },
    {
        "text": "बड़ी बात यह है कि एक छोटा साफ़ संदेश ही सबसे ज़्यादा याद रहता है।",
        "keywords": "kinetic typography big idea",
        "widget_type": "typo",
        "step_label": "एक छोटी बड़ी बात",
        "badge": "मुख्य बात",
        "sfx_cue": "whoosh",
    },
    {
        "text": "आज बस एक छोटा कदम चुनो, उसी से तुम्हारा अगला बड़ा बदलाव शुरू होगा।",
        "keywords": "next step call to action",
        "widget_type": "tip",
        "step_label": "आज का अगला कदम",
        "badge": "अगला कदम",
        "sfx_cue": "click",
    },
)


def _motion_caption_highlights(scene: dict[str, Any], limit: int = 2) -> list[str]:
    tokens = re.findall(r"[A-Za-z0-9\u0900-\u097F]+", str(scene.get("caption") or ""))
    ranked = sorted({token for token in tokens if len(token) >= 4}, key=lambda w: -len(w))
    return ranked[:limit]


def motion_fallback_package(idea: dict[str, Any]) -> dict[str, Any]:
    """Zero-cost Hindi explainer used when no LLM is configured for motion mode."""
    scenes: list[dict[str, Any]] = []
    for beat in _MOTION_FALLBACK_BEATS:
        scene = dict(beat)
        scene["image_prompt"] = _storybook_image(scene.get("keywords", "motion graphics card"))
        scenes.append(scene)
    scenes = fit_word_budget(scenes, low=70, high=90, max_scenes=6, min_scenes=6)
    scenes = _sanitize_motion_scenes(scenes)
    scenes = _apply_captions(scenes)
    for scene in scenes:
        scene["highlight_words"] = _motion_caption_highlights(scene)

    script = " ".join(scene["text"] for scene in scenes)
    topic = _title_case_topic(idea.get("title", ""))
    if _DEVANAGARI_RE.search(topic) and len(topic) <= 62:
        display_title = topic
    else:
        display_title = "एक छोटी आदत, बड़ा बदलाव"

    return {
        "title": truncate(f"{display_title} #Shorts", 92),
        "description": truncate(
            f"{display_title} — एक साफ, आसान तरीका जो आज ही काम आएगा। "
            "#Shorts #Hindi #Explainer",
            290,
        ),
        "tags": ["hindi", "explainer", "motion", "growth", "shorts", "viral"],
        "scenes": scenes,
        "script": script,
        "angle": "Motion Graphics Explainer",
        "video_mode": "motion_graphics",
        "fallback": True,
    }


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
    """Fast LLM hook/script review (0–100), with a free heuristic fallback."""
    animated = video_mode == "animated_2d"
    motion = video_mode == "motion_graphics"
    hook = next(
        (s.strip() for s in re.split(r"(?<=[.!?।])\s+", script or "") if s.strip()), ""
    )
    if not llm_available(config):
        result = heuristic_quality(hook, script, video_mode=video_mode, config=config)
        log.info("QA heuristic score %s/100 (%s)", result["score"], result["reason"])
        return result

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
        log.warning("LLM QA failed (%s) — using heuristic QA", exc)
        result = heuristic_quality(hook, script, video_mode=video_mode, config=config)
        result["reason"] = f"{result['reason']} (LLM QA unavailable)"
        return result

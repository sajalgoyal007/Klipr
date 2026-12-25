"""Typed configuration for the Klipr engine.

Everything is read from environment variables so the same code runs locally,
on a Raspberry Pi, or inside a $0-tier container. Nothing here is required at
import time except Supabase, which is validated when a Database is created.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ENGINE_DIR = Path(__file__).resolve().parent
load_dotenv(ENGINE_DIR / ".env", encoding="utf-8-sig")

_BOM = "\ufeff"


def _clean(value: str | None, default: str = "") -> str:
    """Strip BOMs, accidental quotes and whitespace from an env value.

    `.env` files saved by some editors start with a UTF-8 BOM, and keys copied
    from dashboards often carry a trailing newline/space. Both silently produce
    invalid URLs and 404s, so every value is normalized here.
    """
    raw = default if value is None else value
    return raw.replace(_BOM, "").strip().strip('"').strip("'").strip()


def _env(name: str, default: str = "") -> str:
    return _clean(os.getenv(name), default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(_clean(os.getenv(name), str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_clean(os.getenv(name), str(default)))
    except (TypeError, ValueError):
        return default


def _env_path(name: str, default: str) -> Path:
    raw = Path(_env(name, default)).expanduser()
    return raw if raw.is_absolute() else (ENGINE_DIR / raw).resolve()


def _env_list(name: str, default: str = "") -> tuple[str, ...]:
    raw = _env(name, default)
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name, str(default)).lower()
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    # Supabase
    supabase_url: str = field(default_factory=lambda: _env("SUPABASE_URL"))
    supabase_service_key: str = field(
        default_factory=lambda: _env("SUPABASE_SERVICE_KEY") or _env("SUPABASE_KEY")
    )

    # Data sources
    youtube_api_key: str = field(default_factory=lambda: _env("YOUTUBE_API_KEY"))
    pexels_api_key: str = field(default_factory=lambda: _env("PEXELS_API_KEY"))

    # LLM (OpenAI-compatible). Primary keys stay backward compatible; the
    # optional provider keys enable automatic Groq ↔ Gemini fallback.
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL").rstrip("/"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "openai/gpt-oss-120b"))
    llm_timeout: int = field(default_factory=lambda: _env_int("LLM_TIMEOUT", 90))
    groq_api_key: str = field(default_factory=lambda: _env("GROQ_API_KEY"))
    groq_model: str = field(
        default_factory=lambda: _env("GROQ_MODEL", "qwen/qwen3.8-27b")
    )
    # Ordered Groq models tried when the primary Groq model is unavailable.
    groq_models: tuple[str, ...] = field(
        default_factory=lambda: _env_list(
            "GROQ_FALLBACK_MODELS",
            "openai/gpt-oss-120b",
        )
    )
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    # Optional V2 failover providers (OpenAI-compatible). Absent keys are skipped.
    cerebras_api_key: str = field(default_factory=lambda: _env("CEREBRAS_API_KEY"))
    openrouter_api_key: str = field(default_factory=lambda: _env("OPENROUTER_API_KEY"))
    # Optional Sarvam Bulbul V4 Flash primary TTS. Absent key keeps Gemini/edge-tts.
    sarvam_api_key: str = field(default_factory=lambda: _env("SARVAM_API_KEY"))
    sarvam_tts_model: str = field(
        default_factory=lambda: _env("SARVAM_TTS_MODEL", "bulbul:v4-flash")
    )
    sarvam_tts_speaker: str = field(
        default_factory=lambda: _env("SARVAM_TTS_SPEAKER", "kabir_hi_conversational")
    )
    # Prefer a fast, currently available Gemini text model.
    gemini_model: str = field(
        default_factory=lambda: _env("GEMINI_MODEL", "gemini-2.5-flash")
    )
    gemini_models: tuple[str, ...] = field(
        default_factory=lambda: _env_list(
            "GEMINI_FALLBACK_MODELS", "gemini-2.0-flash,gemini-flash-latest"
        )
    )
    # Gemini native image generation (same GEMINI_API_KEY). This is the fastest
    # free-for-token story illustrator: one 9:16 frame in a couple of seconds,
    # so it is the first provider in the backdrop cascade. ``imagen`` is the
    # secondary route tried when the flash image model is unavailable.
    gemini_image_model: str = field(
        default_factory=lambda: _env("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
    )
    gemini_image_fallback_model: str = field(
        default_factory=lambda: _env(
            "GEMINI_IMAGE_FALLBACK_MODEL", "imagen-3.0-generate-002"
        )
    )
    gemini_image_aspect_ratio: str = field(
        default_factory=lambda: _env("GEMINI_IMAGE_ASPECT_RATIO", "9:16")
    )

    # Zero-cost AI visuals (Pollinations) used when Pexels is not configured.
    # `turbo` is the free tier; `flux` now often returns HTTP 402.
    pollinations_base_url: str = field(
        default_factory=lambda: _env("POLLINATIONS_BASE_URL", "https://image.pollinations.ai/prompt")
    )
    pollinations_model: str = field(default_factory=lambda: _env("POLLINATIONS_MODEL", "turbo"))
    pollinations_timeout: int = field(default_factory=lambda: _env_int("POLLINATIONS_TIMEOUT", 120))
    # Optional Pollinations secret key (sk_…). Without it the free tier allows
    # roughly one new image every 45 seconds per IP; with it, every scene can
    # get its own generated plate.
    pollinations_token: str = field(
        default_factory=lambda: _env("POLLINATIONS_TOKEN") or _env("POLLINATIONS_API_KEY")
    )
    # Extra zero-cost image providers tried before Pollinations. Both are
    # optional; leaving them blank simply skips that provider.
    hf_token: str = field(default_factory=lambda: _env("HF_TOKEN"))
    # First Hugging Face Router route to try. The retired
    # `hf-inference/…/black-forest-labs/FLUX.1-schnell` route returns HTTP 410
    # Gone, so the default is the active SDXL text-to-image route; media.py then
    # falls back to the fal-ai and together FLUX routes and skips the retired URL
    # even if a stale HF_IMAGE_URL is still present in .env.
    hf_image_url: str = field(
        default_factory=lambda: _env(
            "HF_IMAGE_URL",
            "https://router.huggingface.co/hf-inference/models/stabilityai/stable-diffusion-xl-base-1.0",
        )
    )
    cf_account_id: str = field(
        default_factory=lambda: _env("CF_ACCOUNT_ID") or _env("CLOUDFLARE_ACCOUNT_ID")
    )
    cf_api_token: str = field(
        default_factory=lambda: _env("CF_API_TOKEN") or _env("CLOUDFLARE_API_TOKEN")
    )
    # Slow anonymous queues are opt-in. Local craft frames need no image API.
    horde_enabled: bool = field(
        default_factory=lambda: _env_bool("HORDE_ENABLED", False)
    )
    horde_api_key: str = field(
        default_factory=lambda: _env("HORDE_API_KEY", "0000000000")
    )
    horde_url: str = field(
        default_factory=lambda: _env(
            "HORDE_URL", "https://stablehorde.net/api/v2"
        )
    )
    horde_models: tuple[str, ...] = field(
        default_factory=lambda: _env_list(
            "HORDE_MODELS",
            "AlbedoBase XL (SDXL),ICBINP - I Can't Believe It's Not Photography",
        )
    )
    horde_width: int = field(default_factory=lambda: _env_int("HORDE_WIDTH", 576))
    horde_height: int = field(default_factory=lambda: _env_int("HORDE_HEIGHT", 1024))
    # A live anonymous job took ~282s from submit to plate on 2026-12-14, so a
    # 150s budget guaranteed an empty background. The batch shares one deadline
    # across all scenes, so it gets a longer window.
    horde_timeout: int = field(default_factory=lambda: _env_int("HORDE_TIMEOUT", 480))
    horde_batch_timeout: int = field(
        default_factory=lambda: _env_int("HORDE_BATCH_TIMEOUT", 900)
    )
    horde_poll_interval: float = field(
        default_factory=lambda: _env_float("HORDE_POLL_INTERVAL", 3.0)
    )

    # Multi-source scout (all free / no API key). Defaults target viral
    # Hindi storytelling: unexplained mysteries, psychology hooks and Indian
    # viral stories that convert into 30-second cliffhanger micro-stories.
    news_niches: tuple[str, ...] = field(
        default_factory=lambda: _env_list(
            "NEWS_NICHES",
            "unexplained mysteries,psychology facts,unexplained,India viral,strange history",
        )
    )
    reddit_subreddits: tuple[str, ...] = field(
        default_factory=lambda: _env_list(
            "REDDIT_SUBREDDITS",
            "Glitch_in_the_Matrix,nosleep,UnresolvedMysteries,shortscarystories,Damnthatsinteresting",
        )
    )
    # Deep discovery is intentionally wide; the Top-N curation stage below
    # throws away everything except the best 4–5 stories of the day.
    scout_news_limit: int = field(default_factory=lambda: _env_int("SCOUT_NEWS_LIMIT", 8))
    scout_reddit_limit: int = field(default_factory=lambda: _env_int("SCOUT_REDDIT_LIMIT", 10))
    scout_youtube_limit: int = field(
        default_factory=lambda: _env_int("SCOUT_YOUTUBE_LIMIT", 15)
    )
    # yt-dlp spider: newest-first search depth per niche, metadata enrichment
    # budget (each enrichment is one yt-dlp video lookup), static views/hour
    # baseline, and region for the trending feed.
    scout_search_limit: int = field(
        default_factory=lambda: _env_int("SCOUT_SEARCH_LIMIT", 8)
    )
    scout_enrich_limit: int = field(
        default_factory=lambda: _env_int("SCOUT_ENRICH_LIMIT", 5)
    )
    scout_velocity_baseline: float = field(
        default_factory=lambda: _env_float("SCOUT_VELOCITY_BASELINE", 2.0)
    )
    # Spider-only breakout gate: views/hour must beat the pool median by this
    # multiple, the upload must be within the freshness window, and it needs a
    # minimum absolute view count so tiny-channel noise never qualifies.
    scout_velocity_threshold: float = field(
        default_factory=lambda: _env_float("SCOUT_VELOCITY_THRESHOLD", 1.5)
    )
    scout_max_age_hours: int = field(
        default_factory=lambda: _env_int("SCOUT_MAX_AGE_HOURS", 168)
    )
    scout_min_views: int = field(
        default_factory=lambda: _env_int("SCOUT_MIN_VIEWS", 50)
    )
    scout_trending_region: str = field(
        default_factory=lambda: _env("SCOUT_TRENDING_REGION", "IN")
    )
    # Auto-assign the best studio mode to every discovered idea.
    scout_auto_mode: bool = field(
        default_factory=lambda: _env_bool("SCOUT_AUTO_MODE", True)
    )
    daily_top_n: int = field(default_factory=lambda: _env_int("DAILY_TOP_N", 8))
    daily_video_limit: int = field(default_factory=lambda: _env_int("DAILY_VIDEO_LIMIT", 3))
    min_story_score: int = field(default_factory=lambda: _env_int("MIN_STORY_SCORE", 40))
    autopilot_enabled: bool = field(default_factory=lambda: _env_bool("AUTOPILOT_ENABLED", True))
    autopilot_interval_hours: float = field(default_factory=lambda: _env_float("AUTOPILOT_INTERVAL_HOURS", 2.5))
    autopilot_min_score: int = field(default_factory=lambda: _env_int("AUTOPILOT_MIN_SCORE", 60))
    autopilot_auto_publish: bool = field(default_factory=lambda: _env_bool("AUTOPILOT_AUTO_PUBLISH", True))

    # QA Controller.
    qa_min_score: int = field(default_factory=lambda: _env_int("QA_MIN_SCORE", 60))
    qa_min_duration: int = field(default_factory=lambda: _env_int("QA_MIN_DURATION", 12))
    qa_max_duration: int = field(default_factory=lambda: _env_int("QA_MAX_DURATION", 58))

    # Voice / transcription — deep cinematic Hindi narration by default.
    tts_voice: str = field(default_factory=lambda: _env("EDGE_TTS_VOICE", "hi-IN-MadhurNeural"))
    tts_rate: str = field(default_factory=lambda: _env("EDGE_TTS_RATE", "+8%"))
    tts_pitch: str = field(default_factory=lambda: _env("EDGE_TTS_PITCH", "-4Hz"))
    whisper_model: str = field(default_factory=lambda: _env("WHISPER_MODEL", "base"))
    whisper_language: str = field(default_factory=lambda: _env("WHISPER_LANGUAGE", ""))
    whisper_device: str = field(default_factory=lambda: _env("WHISPER_DEVICE", "cpu"))
    whisper_compute_type: str = field(
        default_factory=lambda: _env("WHISPER_COMPUTE_TYPE", "int8")
    )

    # Studio format: 'cinematic' (Dark Cinematic Mystery) or 'animated_2d'
    # (2D Animated Story with illustrated scenes). The writer, voice and
    # producer all read this single value, and can be overridden per idea.
    video_mode: str = field(default_factory=lambda: _env("VIDEO_MODE", "cinematic_story").lower())
    # Warm, emotive Hindi voices for the 2D storybook format.
    animated_tts_voice: str = field(
        default_factory=lambda: _env("ANIMATED_TTS_VOICE", "hi-IN-SwaraNeural")
    )
    animated_tts_voice_alt: str = field(
        default_factory=lambda: _env("ANIMATED_TTS_VOICE_ALT", "hi-IN-MadhurNeural")
    )
    # A slower, warmer storytelling delivery for the illustrated 2D katha.
    # Narration stays low and unhurried; dialogue/questions lift slightly so the
    # voice sounds like a real kathavachak instead of a flat newsreader.
    animated_tts_rate: str = field(
        default_factory=lambda: _env("ANIMATED_TTS_RATE", "-10%")
    )
    animated_tts_pitch: str = field(
        default_factory=lambda: _env("ANIMATED_TTS_PITCH", "-3Hz")
    )
    animated_narration_rate: str = field(
        default_factory=lambda: _env("ANIMATED_NARRATION_RATE", "-10%")
    )
    animated_narration_pitch: str = field(
        default_factory=lambda: _env("ANIMATED_NARRATION_PITCH", "-3Hz")
    )
    animated_dialogue_rate: str = field(
        default_factory=lambda: _env("ANIMATED_DIALOGUE_RATE", "-4%")
    )
    animated_dialogue_pitch: str = field(
        default_factory=lambda: _env("ANIMATED_DIALOGUE_PITCH", "+2Hz")
    )
    # Natural breath between spoken sentences (milliseconds).
    animated_sentence_pause_ms: int = field(
        default_factory=lambda: _env_int("ANIMATED_SENTENCE_PAUSE_MS", 250)
    )
    # Tight conversational gap between character beats (milliseconds).
    animated_speaker_pause_ms: int = field(
        default_factory=lambda: _env_int("ANIMATED_SPEAKER_PAUSE_MS", 120)
    )
    animated_fps: int = field(default_factory=lambda: _env_int("ANIMATED_FPS", 24))
    # Audio + visual fade-out tail after the last spoken word.
    animated_fade_tail: float = field(
        default_factory=lambda: _env_float("ANIMATED_FADE_TAIL", 1.0)
    )
    # Warm cinematic Indian score + transition SFX under the 2D voiceover.
    animated_music_volume: float = field(
        default_factory=lambda: _env_float("ANIMATED_MUSIC_VOLUME", 0.15)
    )
    # Legacy visual-pipeline selector, kept so older .env files still parse.
    # The web renderer paints one full story illustration per scene and no
    # longer reads this value.
    animated_visual_style: str = field(
        default_factory=lambda: _env("ANIMATED_VISUAL_STYLE", "puppet").lower()
    )
    animated_ai_model: str = field(
        default_factory=lambda: _env("ANIMATED_AI_MODEL", "flux")
    )
    # Legacy frame-scale knob, kept so older .env files still parse. The web
    # renderer always captures 720x1280 frames and lets FFmpeg lanczos-upscale
    # them to the full 1080x1920 output.
    animated_render_scale: float = field(
        default_factory=lambda: _env_float("ANIMATED_RENDER_SCALE", 0.5)
    )

    # Headless-Chromium web engine (Motion Graphics + Illustrated Vector Katha).
    # Frames are captured deterministically at `web_fps` and piped into FFmpeg.
    web_fps: int = field(default_factory=lambda: _env_int("WEB_FPS", 24))
    web_jpeg_quality: int = field(
        default_factory=lambda: _env_int("WEB_JPEG_QUALITY", 92)
    )
    # Render's 512MB free tier cannot hold multiple Chromium processes plus
    # FFmpeg. When enabled, Web capture is serialized and Whisper is skipped.
    low_memory_mode: bool = field(
        default_factory=lambda: _env_bool("LOW_MEMORY_MODE", False)
    )
    # Number of parallel Chromium capture workers. Four turns a 144-frame capture
    # from ~20 s into ~8 s on a desktop CPU; capped by the core count. Eight
    # workers oversubscribes and is slower, and six is unstable when FFmpeg is
    # muxing at the same time. Forced to 1 in low-memory mode.
    web_render_workers: int = field(
        default_factory=lambda: _env_int("WEB_RENDER_WORKERS", 4)
    )
    web_music_volume: float = field(
        default_factory=lambda: _env_float("WEB_MUSIC_VOLUME", 0.14)
    )
    motion_music_volume: float = field(
        default_factory=lambda: _env_float("MOTION_MUSIC_VOLUME", 0.14)
    )
    web_timeout_ms: int = field(
        default_factory=lambda: _env_int("WEB_TIMEOUT_MS", 120000)
    )
    # Local paper craft is the default, even when image keys are configured.
    # Set WEB_AI_BACKDROPS=true to opt into Cloudflare-first illustrations.
    web_ai_backdrops: bool = field(
        default_factory=lambda: _env_bool("WEB_AI_BACKDROPS", False)
    )
    web_ai_timeout: int = field(
        default_factory=lambda: _env_int("WEB_AI_TIMEOUT", 9)
    )

    # Rendering
    ffmpeg_bin: str = field(default_factory=lambda: _env("FFMPEG_BIN", "ffmpeg"))
    ffprobe_bin: str = field(default_factory=lambda: _env("FFPROBE_BIN", "ffprobe"))
    temp_dir: Path = field(default_factory=lambda: _env_path("TEMP_DIR", "./.work"))
    output_dir: Path = field(default_factory=lambda: _env_path("OUTPUT_DIR", "./output"))
    video_width: int = field(default_factory=lambda: _env_int("VIDEO_WIDTH", 1080))
    video_height: int = field(default_factory=lambda: _env_int("VIDEO_HEIGHT", 1920))
    video_fps: int = field(default_factory=lambda: _env_int("VIDEO_FPS", 30))
    caption_font: str = field(default_factory=lambda: _env("CAPTION_FONT", "Nirmala UI"))

    # Viral pacing: fast cuts every 2.5–3.5s, suspense drone/heartbeat bed.
    scene_cut_min: float = field(default_factory=lambda: _env_float("SCENE_CUT_MIN", 2.5))
    scene_cut_max: float = field(default_factory=lambda: _env_float("SCENE_CUT_MAX", 3.5))
    music_volume: float = field(default_factory=lambda: _env_float("MUSIC_VOLUME", 0.09))

    # V2 visual resolution budget and credit ledger.
    # `balanced` renders hook/reveal/character plates at V2_HERO_SIZE (720x1280
    # default, tile-aligned 864x1536 optional) and secondary inserts at 512x896.
    v2_visual_profile: str = field(
        default_factory=lambda: _env("V2_VISUAL_PROFILE", "balanced").lower()
    )
    v2_hero_size: str = field(default_factory=lambda: _env("V2_HERO_SIZE", "720x1280"))
    v2_daily_neuron_budget: float = field(
        default_factory=lambda: _env_float("V2_DAILY_NEURON_BUDGET", 10_000)
    )
    v2_balanced_neuron_threshold: float = field(
        default_factory=lambda: _env_float("V2_BALANCED_NEURON_THRESHOLD", 0)
    )
    v2_economy_neuron_threshold: float = field(
        default_factory=lambda: _env_float("V2_ECONOMY_NEURON_THRESHOLD", 0)
    )
    v2_stage_cache_enabled: bool = field(
        default_factory=lambda: _env_bool("V2_STAGE_CACHE_ENABLED", True)
    )

    # Behaviour
    velocity_threshold: float = field(
        default_factory=lambda: _env_float("VELOCITY_THRESHOLD", 3.0)
    )
    fallback_avg_views: int = field(default_factory=lambda: _env_int("FALLBACK_AVG_VIEWS", 1000))
    scout_interval_minutes: int = field(
        default_factory=lambda: _env_int("SCOUT_INTERVAL_MINUTES", 20)
    )
    worker_poll_seconds: int = field(default_factory=lambda: _env_int("WORKER_POLL_SECONDS", 30))
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO").upper())

    # Hard product limits.
    max_daily_limit: int = 8
    target_duration_seconds: int = 35

    def __post_init__(self) -> None:
        # Render's small-tier containers die if Chromium and the frame buffer
        # coexist with the API process. Force the safe path regardless of an
        # older LOW_MEMORY_MODE=false value still set in the dashboard.
        on_render = os.getenv("RENDER", "").strip().lower() in {"1", "true", "yes"}
        if on_render and not self.low_memory_mode:
            object.__setattr__(self, "low_memory_mode", True)
        # Frozen dataclass: override the requested worker count rather than
        # trusting a stale WEB_RENDER_WORKERS value from an existing .env.
        if self.low_memory_mode and self.web_render_workers != 1:
            object.__setattr__(self, "web_render_workers", 1)

    def missing_supabase(self) -> list[str]:
        missing: list[str] = []
        if not self.supabase_url:
            missing.append("SUPABASE_URL")
        if not self.supabase_service_key:
            missing.append("SUPABASE_SERVICE_KEY")
        return missing

    def require_supabase(self) -> None:
        missing = self.missing_supabase()
        if missing:
            raise RuntimeError(
                "Missing Supabase configuration: " + ", ".join(missing)
                + ". Copy engine/.env.example to engine/.env and fill it in."
            )

    def resolve_video_mode(self, value: str | None = None) -> str:
        """Return a valid studio format, defaulting to cinematic_story V2."""
        mode = (value or self.video_mode or "cinematic_story").strip().lower()
        allowed = {"cinematic", "cinematic_story", "animated_2d", "motion_graphics"}
        if mode not in allowed:
            return "cinematic_story"
        return mode

    def resolve_visual_style(self, value: str | None = None) -> str:
        """Return the animated visual pipeline: fast puppet/hybrid or AI storybook."""
        style = (value or self.animated_visual_style or "puppet").strip().lower()
        return style if style in {"puppet", "hybrid", "ai_storybook"} else "puppet"

    def voice_for_mode(self, mode: str | None = None) -> str:
        """Pick the narration voice for a studio format."""
        if self.resolve_video_mode(mode) == "animated_2d":
            return self.animated_tts_voice
        return self.tts_voice

    def prosody_for_mode(self, mode: str | None = None) -> tuple[str, str]:
        """Return the `(rate, pitch)` edge-tts prosody for a studio format.

        The 2D storybook voice is deliberately slower and slightly lower so it
        feels like a warm bedtime narration rather than a news read.
        """
        if self.resolve_video_mode(mode) == "animated_2d":
            return self.animated_tts_rate, self.animated_tts_pitch
        return self.tts_rate, getattr(self, "tts_pitch", "-4Hz")


CFG = Config()

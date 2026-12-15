# Klipr

**A zero-cost, multi-agent autonomous Hindi Shorts storytelling studio.**

Klipr watches channels you choose, runs a two-stage **Deep Scout** across YouTube, Google News and Reddit, scores every candidate 0–100 for viral-story potential, and keeps only the **top 4–5 stories per day**. Each winner becomes an original **30–38 second Hindi cliffhanger micro-story**: natural spoken Devanagari narration in a deep cinematic voice, dark AI-art scene plates, word-by-word pop captions, film grain, handheld motion and a suspense drone/heartbeat bed. A QA Controller reviews every render before publishing on a schedule you control. Everything runs on free tiers and open-source tooling.

```
YouTube RSS ─┐                        Deep Scout funnel
Google News ─┼─► deep discovery ─► story_score ─► Top 4–5 / day ─► viral_ideas
Reddit hot  ─┘        (50–100+ candidates)         │
                                                   ▼
                          producer.py ─► Hindi script ─► voice ─► 1080x1920 render
                                                   │                         │
                                                   │                         ▼
                                                   │                  QA Controller (Manager Agent)
                                                   │                         │ pass
                                                   ▼                         ▼
                                             brain_memory ◄──── draft ─► dashboard ─► YouTube
                                                   ▲
                                     Next.js control plane (Cyber-Spider graph, OAuth, cron publish)
```

---

## What you get

### Local paper-cutout studio and n8n

`animated_2d` now defaults to a zero-image-API paper theatre: textured stages,
jointed SVG characters, voice-reactive mouths, scene props, Hindi badges and
torn-paper Devanagari captions. Cloudflare-first illustrated plates are opt-in;
AI Horde defaults off. See [automation setup](n8n/README.md) for the local API
on port **8001** and the importable four-hour n8n workflow.

```powershell
.\engine\.venv\Scripts\python.exe .\engine\api_server.py
```

- **Deep Scout Top-5 funnel** — Stage 1 scans 50–100+ candidates across YouTube RSS outliers, breaking Google News stories (mystery / psychology / unexplained / India viral) and high-engagement Reddit threads. Every candidate is scored **0–100** for viral-story potential. Stage 2 keeps only the **top 4–5** queued stories per day and marks the rest `skipped` with an explicit reason such as `"Low story score (54/100)"` or `"Duplicate topic"`.
- **Hindi storytelling engine** — the writer produces gripping, natural **spoken Hindi in Devanagari** (with familiar Hinglish words where a real narrator would use them) across a 4-act structure: Hook → Escalation → Twist → Loop. 70–90 words, 6 scenes, 30–38 seconds. Titles/descriptions are Hindi; image prompts, keywords and tags stay English for generation and SEO.
- **Offline Hindi fallback writer** — even with no LLM key, the $0 pipeline composes a four-act Hindi mystery from curated Devanagari beats instead of generic English templates.
- **Deep cinematic Hindi voice** — default `edge-tts` voice `hi-IN-MadhurNeural` at `rate="+8%"`, `pitch="-4Hz"`, with multilingual `faster-whisper` (`base`) auto-detecting the language for word timings.
- **Central Brain** — hashes every topic, rejects duplicates with the exact reason `"Duplicate topic"`, remembers every produced concept, and feeds top-performing niche hooks back into the writer.
- **Dark cinematic scene plates** — each scene carries a rich English `image_prompt`, so Pollinations `turbo` generates moody, specific thriller art instead of generic stock filler (Pexels → Pollinations → Wikimedia → multi-stop gradient).
- **High-impact pop captions** — bold centered 2–3 word chunks (`Alignment=2`, `Fontsize=68`, `MarginV=400`), active word in bright yellow (`&H0000FFFF&`), thick black outline (`Outline=5`) + shadow (`Shadow=3`) and a subtle `\t` scale pop. Devanagari-aware tokenizer so Hindi words are never dropped.
- **Cinematic 30–38 s edit** — never a flat plate: multi-stop moody gradients, animated film grain (`noise=alls=12:allf=t`), handheld drift + `zoompan` push from **1.0 → 1.14x**, contrast/vignette grading, white flash cuts and fast scene changes, plus a zero-cost suspense drone + heartbeat bed at `volume=0.09`.
- **2D Animated Story (Puppet & Expressions)** — an optional studio format rendered locally with **Pillow + FFmpeg** at 24 fps, 1080×1920. Layered characters (`krishna_child`, `sage_rishi`, `modern_narrator`, plus `yashoda_maa` in two-shots) get head tilt, periodic blinks, curved-sleeve arms with rounded hands (four poses: `open_palms_explain`, `hands_on_hips`, `hand_on_chest`, `namaste_bless`), audio-amplitude lip-sync from the real voiceover WAV, and `happy`/`curious`/`emotional`/`surprised` expressions driven by each scene's mood tag. Every story cuts between true over-the-shoulder frames — **`ots_listener`** (blurred Yashoda shoulder with sharp Krishna) and **`ots_krishna`** (blurred Krishna shoulder facing a sharp Yashoda with saree, bun, bindi and butter-pot) — plus a **`hero_closeup`** 1.30→1.45× push-in where wonder beats (`ब्रह्मांड`, `मुख`, `सितारे`, `चांद`) open a glowing swirling galaxy from Krishna's mouth. Scenic pans still cover non-Krishna stories. The voiceover is synthesised **sentence-by-sentence** with a real kathavachak cadence — narration at `-10%` / `-3Hz`, dialogue and questions at `-4%` / `+2Hz`, 250 ms natural pauses — then a soft low-passed harmonic pad (or a royalty-free flute/tanpura loop dropped into `engine/assets/`) plays at `0.06` gain, and the final word fades over 1 s instead of cutting dead. Krishna also gets a golden mukut, peacock feather, rosy cheeks, animated brows and pitambar folds. Lotus petals, fireflies/diya embers, swaying foliage and drifting clouds keep the frame alive. Switch it from the **Studio** toggle in the header; the writer then produces warm Hindi moral/devotional stories with per-scene `emotion`/`gesture` tags and a softer `hi-IN-SwaraNeural` voice. When creating a 2D draft you can also attach an optional `.mp3`/`.wav` voiceover — Klipr uploads it, re-times the scenes to Whisper's transcript, and lip-syncs the puppets to your own recording.
- **Katran-style Cyber-Spider UI** — the Brain & Controller network is an animated SVG spider with glowing emerald/cyan mechanical legs, thorax and pulsing eyes crawling along web filaments between the Central Brain, niche hubs and memory nodes. Pulse rings, flowing threads and a **Deep Funnel Stats** banner show `Scanned Today → Shortlisted Top 5 → QA Passed`.
- **Self-healing LLM chain** — BOM-safe env parsing, exact HTTP error bodies in logs, and automatic model discovery when a provider retires a model ID (no more silent 404s).
- **QA Controller / Manager Agent** — `ffprobe`-checks video/audio, duration (12–58 s), file size and captions, then runs a fast LLM hook/script review. Anything below **70/100** is blocked before upload with a full audit row.
- **Live Pipeline Kanban** — real-time Making → Waiting Approval → Scheduled → Uploaded Today view at the top of the Studio.
- **Drafts & Studio** — edits title, description, tags, and script; previews the rendered MP4; approves, rejects, or publishes instantly.
- **Weekly Autopilot** — a UTC grid of upcoming posting slots, daily limits (1–5), and Ask-First vs. Autopilot modes.
- **Connections** — Google/YouTube OAuth, publish-cycle trigger, and readiness indicators for every optional integration.
- **External worker** — a continuous Python loop that scouts, curates the daily Top-5 and produces drafts up to the daily limit.
- **Fail-open, zero-cost design** — every paid/optional integration has a free fallback. With only Supabase configured you can still run the whole pipeline.

---

## Repository layout

```
Klipr/
├─ supabase/
│  ├─ schema.sql           # fresh install: tables, indexes, trigger, bucket, RLS, story_score
│  ├─ migration_v2.sql     # v1 upgrades: brain_memory + controller_logs + source columns
│  ├─ migration_v3.sql     # Deep Scout upgrade: viral_ideas.story_score + index
│  ├─ migration_v4.sql     # Studio formats: video_mode on ideas, drafts and settings
│  └─ migration_v5.sql     # Custom katha voiceover: viral_ideas.voiceover_url + voiceovers bucket
├─ engine/
│  ├─ assets/              # optional royalty-free flute / tanpura loop for the 2D katha bed
│  ├─ config.py            # typed env configuration (Hindi voice + funnel defaults)
│  ├─ db.py                # Supabase repository, ranked queue + slot math
│  ├─ scout.py             # Deep Scout: discovery + 0–100 story scoring + Top-N curation
│  ├─ brain.py             # Central Brain: topic hashing, dedupe, hooks, memory
│  ├─ controller.py        # QA Controller: media gate + LLM quality review
│  ├─ producer.py          # idea → Hindi script → voice → captions → MP4 → QA → Storage
│  ├─ worker.py            # continuous scout/curate/produce loop with daily cap
│  ├─ media.py             # YouTube, yt-dlp, Pexels, Pollinations turbo, Wikimedia, Hindi TTS
│  ├─ llm.py               # Hindi story prompts + model discovery + Groq/Gemini fallback + QA
│  ├─ captions.py          # Devanagari-aware word-by-word karaoke pop ASS captions
│  ├─ render.py            # FFmpeg 1080x1920 grain/drift/flash render + procedural music
│  ├─ animator.py          # 2D puppet animator: Pillow characters, lip-sync, particles
│  ├─ requirements.txt
│  └─ .env.example
└─ dashboard/
   ├─ src/app/             # App Router pages + API routes + cyber-spider CSS
   ├─ src/components/      # dark Katran-style UI, pipeline, Cyber-Spider brain graph, QA feed
   ├─ src/lib/             # Supabase, YouTube OAuth/upload, scheduling
   └─ .env.example
```

---

## Prerequisites

| Requirement | Notes |
| --- | --- |
| **Node.js 20+** | Dashboard (Next.js 15). |
| **Python 3.10 – 3.12** | 3.13/3.14 may lack `faster-whisper` wheels. |
| **FFmpeg + ffprobe** | On `PATH`, or set `FFMPEG_BIN` / `FFPROBE_BIN`. |
| **Supabase project** | Free tier is enough. |
| **Google Cloud project** | For YouTube uploads (OAuth). Optional for scouting. |
| **Pexels / LLM / YouTube API keys** | All optional. Free tiers recommended. |

Install FFmpeg:

```powershell
# Windows
winget install Gyan.FFmpeg
```

```bash
# macOS
brew install ffmpeg
# Debian / Ubuntu
sudo apt install ffmpeg
```

---

## 1 · Set up Supabase

1. Create a project at [supabase.com](https://supabase.com).
2. Open **SQL Editor**.
   - **Fresh install:** paste the entire contents of [`supabase/schema.sql`](supabase/schema.sql) and run it.
   - **Upgrading an existing project:** run [`supabase/migration_v2.sql`](supabase/migration_v2.sql) if the Brain/QA tables are missing, then [`supabase/migration_v3.sql`](supabase/migration_v3.sql) for the Deep Scout `story_score` column, then [`supabase/migration_v4.sql`](supabase/migration_v4.sql) for the Studio Format `video_mode` columns. All are idempotent and never touch existing rows.
   The scripts create/upgrade:
   - `channels_to_watch`, `viral_ideas` (+ `source_type`, `skip_reason`, `story_score`), `drafts`, `settings`
   - `brain_memory` (Central Brain concepts + winning hooks)
   - `controller_logs` (QA Controller audit trail)
   - indexes (including `viral_ideas_story_score_idx`), the singleton settings row, and an `updated_at` trigger
   - a public `drafts` storage bucket (50 MB limit, `video/mp4` only)
   - **RLS enabled with no anon policies** — only the service role can read/write
3. From **Project Settings → API**, copy:
   - Project URL → `SUPABASE_URL`
   - `service_role` secret → `SUPABASE_SERVICE_KEY` (engine) / `SUPABASE_SERVICE_ROLE_KEY` (dashboard)

> **Migration guard:** `engine/brain.py` and `engine/controller.py` degrade gracefully if `migration_v2.sql` has not been applied, `scout.py` still works without `migration_v3.sql` (it retries inserts without `story_score`), `db.py` keeps saving ideas/drafts/settings without `migration_v4.sql` (it retries writes without `video_mode`), and the custom-voiceover upload simply stays hidden without `migration_v5.sql` — the pipeline keeps running, but the 2D studio toggle and uploaded katha audio need the new columns to persist.

> **Security:** the service role key bypasses RLS. Keep it server-side only. Never commit `.env` files or expose the key to the browser.

---

## 2 · Set up the engine

```bash
cd engine
python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env        # Windows: copy .env.example .env
```

Fill in `engine/.env`:

```dotenv
SUPABASE_URL=https://YOUR_PROJECT.supabase.co
SUPABASE_SERVICE_KEY=your-service-role-key

# Optional — each unlocks a better path, never required.
YOUTUBE_API_KEY=          # faster view/duration checks
PEXELS_API_KEY=           # real b-roll; blank → Pollinations turbo → Wikimedia → gradient
LLM_BASE_URL=             # blank → built-in Hindi four-act story writer
LLM_API_KEY=
LLM_MODEL=llama-3.3-70b-versatile

# Optional: automatic Groq ↔ Gemini fallback + dynamic model discovery on 404
GROQ_API_KEY=
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash

# Deep Hindi voice (default) + multilingual Whisper auto-language
EDGE_TTS_VOICE=hi-IN-MadhurNeural
EDGE_TTS_RATE=+8%
EDGE_TTS_PITCH=-4Hz
WHISPER_MODEL=base
WHISPER_LANGUAGE=          # blank = auto-detect
CAPTION_FONT=Nirmala UI    # use Noto Sans Devanagari on Linux

# Deep Scout: wide discovery, then Top-5 daily curation
NEWS_NICHES=unexplained mysteries,psychology facts,unexplained,India viral,strange history
REDDIT_SUBREDDITS=Glitch_in_the_Matrix,nosleep,UnresolvedMysteries,shortscarystories,Damnthatsinteresting
SCOUT_NEWS_LIMIT=8
SCOUT_REDDIT_LIMIT=10
SCOUT_YOUTUBE_LIMIT=15
DAILY_TOP_N=5
MIN_STORY_SCORE=40
QA_MIN_SCORE=70
QA_MIN_DURATION=12
QA_MAX_DURATION=58
```

Free LLM options (OpenAI-compatible):

| Provider | `LLM_BASE_URL` | Example model |
| --- | --- | --- |
| Groq | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| Ollama (local) | `http://localhost:11434/v1` | `llama3.1` |

`LLM_BASE_URL` is normalized, so a trailing `/` or an existing `/chat/completions` never produces a duplicated path. If the primary provider returns a 404/429/network error and `GROQ_API_KEY` or `GEMINI_API_KEY` is present, the next provider is tried automatically.

Smoke-test the pipeline:

```bash
python scout.py --dry-run      # score 50–100+ candidates, write nothing
python scout.py                # discover, score, then keep only the Top-5 queued stories
python producer.py --idea-id 1 # render + QA one Hindi idea end-to-end
python worker.py --once        # scout + curate Top-5 + produce what fits today, then exit
```

Run the always-on worker:

```bash
python worker.py
# python worker.py --skip-scout    # only curate + render the current shortlist
# python worker.py --scout-only    # only run discovery + Top-5 curation
# python worker.py --once          # cron/scheduler friendly
```

Keep it alive with **pm2**, **systemd**, **Windows Task Scheduler**, or any free process host. The worker handles `SIGINT`/`SIGTERM` gracefully.

### What the producer does

1. Picks the **highest story-score** `queued` idea, infers its niche, and queries the **Central Brain** for past topics and top hooks. A duplicate is marked `skipped` with reason `"Duplicate topic"` before any render starts.
2. Assigns one of four story styles, then asks the LLM for a Hindi title, description, tags, and a **70–90 word / 30–38 s** six-scene micro-story: Hook → Escalation → Twist → Loop. Spoken text is natural Devanagari Hindi; `image_prompt`, `keywords` and `tags` stay English. Without an LLM it composes the same four-act Hindi mystery from built-in Devanagari beats. If a configured model has been retired (HTTP 404), it queries the provider's `/models` endpoint and retries with a model the key can actually use.
3. Generates a deep cinematic Hindi voiceover with `edge-tts` (`hi-IN-MadhurNeural`, `rate="+8%"`, `pitch="-4Hz"`). For `animated_2d` it instead synthesises **sentence-by-sentence** with kathavachak prosody (narration `-10%` / `-3Hz`, dialogue `-4%` / `+2Hz`, 250 ms pauses); if the idea has an uploaded `voiceover_url`, that real recording is used as the source of truth and Whisper re-times the scenes to it.
4. Aligns words with multilingual `faster-whisper` (`base`, auto language detection) and builds Devanagari-aware word-by-word pop captions (`Alignment=2`, `Fontsize=68`, `MarginV=400`, `Outline=5`, `Shadow=3`).
5. Fetches portrait b-roll from Pexels. If `PEXELS_API_KEY` is blank, it requests free 1080×1920 dark-cinematic thriller scene images from **Pollinations `turbo`** (`nologo=true&enhance=true`) using each scene's `image_prompt`, then real photos from **Wikimedia Commons**, and only uses a generated multi-stop gradient plate if both keyless sources fail.
6. Renders 1080×1920 @ 30 fps with FFmpeg: fast cuts every 2.5–3.5 s, handheld drift + `zoompan` push from **1.0 → 1.14x**, animated film grain (`noise=alls=12:allf=t`), `vignette` + contrast grading, white flash cuts, burned-in karaoke captions, and a suspense drone + heartbeat bed (`aevalsrc` + `anoisesrc`, `volume=0.09`) mixed under the voiceover with `amix`. The renderer uses inline `-filter_complex` (with `-/filter_complex` and legacy fallbacks) so it works on modern FFmpeg builds, and escapes Windows subtitle paths safely.
7. Runs the **QA Controller** *before* upload:
   - `ffprobe` confirms a real vertical video stream + audio stream
   - duration is between 12 s and 58 s
   - the MP4 is non-trivial in size
   - captions are non-empty
   - the LLM (or heuristic fallback) scores hook + script **≥ 70/100**
8. If QA fails, the producer inserts a `rejected` draft with no video URL, writes a `controller_logs` row explaining the block, and never uploads to YouTube.
9. If QA passes, uploads the MP4 to Supabase Storage, inserts the draft:
   - **Ask-First** → `waiting_ok`
   - **Autopilot** → `scheduled` at the next free posting slot
10. Remembers the produced concept + winning hook in `brain_memory` for future dedupe and guidance.

Status flow:

```
viral_ideas: queued → processing → completed | skipped ("Duplicate topic" | "Low story score (NN/100)")
drafts:      waiting_ok → scheduled → posted
                    └──► rejected (QA block or manual) ──► restore → waiting_ok
controller_logs: one audit row per render — passed, quality_score, checks, reason
```

---

## 3 · Set up the dashboard

```bash
cd dashboard
npm install
cp .env.example .env.local   # Windows: copy .env.example .env.local
npm run dev                  # http://localhost:3000
```

Minimum `dashboard/.env.local`:

```dotenv
SUPABASE_URL=https://YOUR_PROJECT.supabase.co
SUPABASE_SERVICE_ROLE_KEY=your-service-role-key
NEXT_PUBLIC_APP_URL=http://localhost:3000
```

Without Supabase keys the dashboard still loads and shows a setup checklist instead of crashing.

Production build:

```bash
npm run build
npm run start
```

> The dashboard and engine share the same Supabase project but use separate env files. Engine service readiness flags (`ENGINE_PEXELS_CONFIGURED`, `ENGINE_LLM_CONFIGURED`, `ENGINE_YOUTUBE_API_CONFIGURED`) are display-only booleans in the dashboard; the engine reads its own `engine/.env`.

---

## 4 · Connect YouTube (Google OAuth)

1. In [Google Cloud Console](https://console.cloud.google.com/):
   - Create/select a project.
   - **APIs & Services → Library →** enable **YouTube Data API v3**.
   - **OAuth consent screen →** External, add your Google account as a **test user**.
   - **Credentials → Create credentials → OAuth client ID → Web application**.
2. Add this **Authorized redirect URI** exactly:
   ```
   {NEXT_PUBLIC_APP_URL}/api/auth/youtube/callback
   ```
   For local development: `http://localhost:3000/api/auth/youtube/callback`
3. Put the client credentials in `dashboard/.env.local`:
   ```dotenv
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   ```
4. Restart the dashboard, open **Connections → Connect YouTube**, and approve access.

Klipr requests `youtube.upload` and `youtube.readonly`, stores tokens in `settings.youtube_tokens`, and refreshes access tokens server-side. Reconnect if the refresh token is revoked.

> New Google Cloud projects may upload as **private/unlisted** until the YouTube API audit is complete. This is a Google restriction, not a Klipr setting.

---

## 5 · Schedule publishing

Due drafts (`status = scheduled` and `scheduled_for <= now`) are published by:

| Trigger | Endpoint |
| --- | --- |
| Dashboard **Post due drafts now** | `POST /api/publish` |
| External scheduler / cron | `GET|POST /api/cron/publish` |
| Instant per-draft publish | `PATCH /api/drafts/:id` with `{"action":"post_now"}` |

Protect the cron endpoint with a secret:

```dotenv
# dashboard/.env.local
CRON_SECRET=generate-a-long-random-string
```

Call it with any of:

```
Authorization: Bearer $CRON_SECRET
x-cron-secret: $CRON_SECRET
?secret=$CRON_SECRET
```

Example schedules (every 5 minutes):

- **cron-job.org / UptimeRobot:** `https://your-app.com/api/cron/publish?secret=...`
- **GitHub Actions:**
  ```yaml
  on:
    schedule: [{ cron: "*/5 * * * *" }]
  jobs:
    publish:
      runs-on: ubuntu-latest
      steps:
        - run: curl -fsS -H "Authorization: Bearer ${{ secrets.CRON_SECRET }}" https://your-app.com/api/cron/publish
  ```
- **Vercel Cron** (`vercel.json`):
  ```json
  { "crons": [{ "path": "/api/cron/publish", "schedule": "*/5 * * * *" }] }
  ```

You can also skip cron entirely and use **Post due drafts now** from the Connections tab. Keep `maxDuration` in mind on serverless hosts; the route processes up to 10 drafts per call.

---

## Control bar & tabs

| Control | Behavior |
| --- | --- |
| **Scout Active** | Live count of active channels being monitored. |
| **Ask-First / Autopilot** | Ask-First holds every draft in `waiting_ok`; Autopilot schedules it automatically. |
| **Studio (Dark Cinematic / 2D Puppet)** | Picks the renderer for new ideas and one-click Produce: dark-cinematic scene plates with Ken Burns motion, or a Pillow puppet story with expressions, lip-sync and particles. |
| **Daily limit (1–5)** | Hard cap on drafts generated per UTC day; enforced by the worker and validated by the API. |
| **Drafts & Studio** | Live 4-column pipeline (Making → Waiting Approval → Scheduled → Uploaded Today). Edit copy, preview video, Approve → next free slot, Post Now, Reject, Restore. |
| **Live Viral Radar** | Deep Scout funnel: today's scanned count, Top-5 shortlist, Picked vs Skipped badges with `story_score` and skip reasons. Add/pause/delete channels, inspect velocity and transcripts, Generate Reel. |
| **Brain & Controller** | Animated Cyber-Spider crawling the Central Brain web across niches and memory nodes, Deep Funnel Stats (`Scanned Today → Shortlisted Top 5 → QA Passed`), recent topics, winning hooks, plus the live QA Controller feed with quality scores, per-check pass/fail and blocked reasons. |
| **Weekly Autopilot** | 7-day UTC grid of slots and scheduled drafts. |
| **Connections** | YouTube connect/disconnect, integration readiness, run a publish cycle. |

**Posting slots** are stored as `HH:MM` and interpreted in **UTC** everywhere (dashboard, worker, cron). Change them directly in `settings.posting_slots` or via the API if you want a different cadence.

---

## Configuration reference

### `engine/.env`

| Variable | Default | Purpose |
| --- | --- | --- |
| `SUPABASE_URL` / `SUPABASE_SERVICE_KEY` | — | **Required.** Server-side Supabase access. |
| `YOUTUBE_API_KEY` | empty | Refine views/duration. Fallback: RSS + yt-dlp. |
| `PEXELS_API_KEY` | empty | Portrait b-roll. Fallback: Pollinations `turbo` → Wikimedia Commons → gradients. |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | empty | Hindi script generation. Fallback: provider model discovery → built-in four-act Hindi story writer. |
| `GROQ_API_KEY` / `GROQ_MODEL` | empty / `llama-3.3-70b-versatile` | Optional Groq endpoint. Retired model IDs are auto-replaced via `/models`. |
| `GROQ_FALLBACK_MODELS` | `llama-3.3-70b-versatile,llama-3.1-8b-instant` | Ordered Groq models tried before dynamic discovery. |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | empty / `gemini-2.5-flash` | Optional Gemini endpoint; auto-discovers a working model on 404. |
| `POLLINATIONS_BASE_URL` / `POLLINATIONS_MODEL` / `POLLINATIONS_TIMEOUT` | `https://image.pollinations.ai/prompt` / `turbo` / `120` | Free 1080×1920 scene images (`flux` now returns 402). |
| `NEWS_NICHES` | `unexplained mysteries,psychology facts,unexplained,India viral,strange history` | Google News RSS queries for the Deep Discovery pass. |
| `REDDIT_SUBREDDITS` | `Glitch_in_the_Matrix,nosleep,UnresolvedMysteries,shortscarystories,Damnthatsinteresting` | Reddit hot Atom/RSS sources (public, no key). |
| `SCOUT_YOUTUBE_LIMIT` / `SCOUT_NEWS_LIMIT` / `SCOUT_REDDIT_LIMIT` | `15` / `8` / `10` | Candidates per source per scan (the funnel targets 50–100+ per day). |
| `DAILY_TOP_N` | `5` | Stage 2 keeps only this many top-scoring queued stories per day (clamped 1–5). |
| `MIN_STORY_SCORE` | `40` | Discovery floor; below this a candidate is `skipped` with `Low story score (NN/100)`. |
| `QA_MIN_SCORE` | `70` | LLM/heuristic quality gate; below this the draft is blocked. |
| `QA_MIN_DURATION` / `QA_MAX_DURATION` | `12` / `58` | Allowed render duration in seconds. |
| `EDGE_TTS_VOICE` | `hi-IN-MadhurNeural` | Deep Hindi storytelling voice. |
| `VIDEO_MODE` | `cinematic` | Default studio format: `cinematic` or `animated_2d`. Per-idea `video_mode` and the dashboard Studio toggle override it. |
| `ANIMATED_TTS_VOICE` / `ANIMATED_TTS_VOICE_ALT` | `hi-IN-SwaraNeural` / `hi-IN-MadhurNeural` | Warm moral/devotional voices for the 2D puppet format. |
| `ANIMATED_TTS_RATE` / `ANIMATED_TTS_PITCH` | `-10%` / `-3Hz` | Base kathavachak narration prosody for the 2D puppet voice. |
| `ANIMATED_DIALOGUE_RATE` / `ANIMATED_DIALOGUE_PITCH` | `-4%` / `+2Hz` | Slightly higher, tender prosody for quoted dialogue and questions. |
| `ANIMATED_SENTENCE_PAUSE_MS` | `250` | Natural silence inserted between sentence-by-sentence TTS segments. |
| `ANIMATED_FADE_TAIL` | `1.0` | Seconds of audio + visual fade after the final spoken word. |
| `ANIMATED_FPS` | `24` | Frame rate for the Pillow puppet animator (12–30). |
| `ANIMATED_MUSIC_VOLUME` | `0.06` | Soft low-passed harmonic pad (or `engine/assets/` flute loop) under the 2D voiceover. |
| `EDGE_TTS_RATE` / `EDGE_TTS_PITCH` | `+8%` / `-4Hz` | Slower, deeper cinematic delivery; keeps 70–90 Hindi words inside 30–38 s. |
| `WHISPER_MODEL` / `WHISPER_LANGUAGE` | `base` / empty (auto) | Multilingual local caption alignment. |
| `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` | `cpu` / `int8` | Local caption alignment runtime. |
| `FFMPEG_BIN` / `FFPROBE_BIN` | `ffmpeg` / `ffprobe` | Binary names or absolute paths. |
| `TEMP_DIR` / `OUTPUT_DIR` | `./.work` / `./output` | Scratch and rendered files. |
| `VIDEO_WIDTH` / `VIDEO_HEIGHT` / `VIDEO_FPS` | `1080` / `1920` / `30` | Output format. |
| `CAPTION_FONT` | `Nirmala UI` | Devanagari-capable font; use `Noto Sans Devanagari` on Linux. |
| `SCENE_CUT_MIN` / `SCENE_CUT_MAX` | `2.5` / `3.5` | Target seconds between visual cuts. |
| `MUSIC_VOLUME` | `0.09` | Suspense drone/heartbeat bed level under the voiceover. |
| `VELOCITY_THRESHOLD` | `3.0` | Outlier cutoff. |
| `FALLBACK_AVG_VIEWS` | `1000` | Baseline when a channel has no average. |
| `SCOUT_INTERVAL_MINUTES` | `20` | Time between scout passes. |
| `WORKER_POLL_SECONDS` | `30` | Worker loop interval. |
| `LOG_LEVEL` | `INFO` | Python logging level. |

### `dashboard/.env.local`

| Variable | Default | Purpose |
| --- | --- | --- |
| `SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY` | — | **Required.** Server-side Supabase access. |
| `NEXT_PUBLIC_APP_URL` | `http://localhost:3000` | Public origin; must match the OAuth redirect URI. |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | empty | YouTube OAuth/upload. |
| `CRON_SECRET` | empty | Protect `/api/cron/publish`. Empty allows unauthenticated local calls. |
| `DASHBOARD_USER` / `DASHBOARD_PASSWORD` | empty | Optional HTTP Basic auth for the whole dashboard. |
| `ENGINE_PEXELS_CONFIGURED` | `false` | Readiness badge only. |
| `ENGINE_LLM_CONFIGURED` | `false` | Readiness badge only. |
| `ENGINE_YOUTUBE_API_CONFIGURED` | `false` | Readiness badge only. |

---

## API routes

| Route | Methods | Purpose |
| --- | --- | --- |
| `/api/dashboard` | GET | Full snapshot for the UI (settings, drafts, ideas, channels, brain memory, QA logs). |
| `/api/settings` | GET, PATCH | Mode, daily limit, disconnect YouTube. |
| `/api/channels` | GET, POST | List/add watched channels. |
| `/api/channels/:id` | PATCH, DELETE | Pause/resume or delete a channel. |
| `/api/ideas/:id` | PATCH | `{"action":"generate"}` → queue for the worker. |
| `/api/drafts/:id` | PATCH | Edit copy or `approve`, `post_now`, `reject`, `restore`. |
| `/api/publish` | POST | Publish all due drafts now (dashboard trigger). |
| `/api/cron/publish` | GET, POST | Secret-protected scheduled publish (`?limit=1..10`). |
| `/api/auth/youtube` | GET | Start Google OAuth. |
| `/api/auth/youtube/callback` | GET | Exchange code, store tokens, show channel. |

All routes are Node.js runtime and use the Supabase service role server-side. Basic auth (when enabled) protects everything except the OAuth callback and `/api/cron/*`.

---

## Zero-cost fallbacks

| Feature | With a key | Without a key |
| --- | --- | --- |
| Idea sources | YouTube Data API (10k free units/day) | YouTube RSS + Google News RSS + Reddit hot Atom/RSS |
| View counts | YouTube Data API | RSS + yt-dlp metadata |
| Transcript | yt-dlp subtitles | Idea is still enqueued with title + summary |
| Script | Groq/Gemini/Ollama (Hindi prompt + auto model discovery) | Built-in four-act Hindi (Devanagari) mystery writer |
| B-roll | Pexels portrait clips | Pollinations `turbo` dark-cinematic thriller art → Wikimedia Commons → multi-stop gradient plates |
| Motion | Handheld 1.0→1.14x push, grain and flash cuts every 2.5–3.5 s | Same motion, grain and grading on gradient plates |
| Music | Procedural `aevalsrc`/`anoisesrc` bed (always free) | — |
| Voice | `edge-tts` Hindi `hi-IN-MadhurNeural` at `+8%` / `-4Hz` (always free) | — |
| Captions | Multilingual `faster-whisper` + Devanagari tokenizer (local) | — |
| QA | LLM hook/script review | Deterministic heuristic score |
| Storage / DB | Supabase free tier | — |
| Hosting | Local / self-host | Works with no paid keys |

---

## Troubleshooting

**Dashboard shows “Finish connecting Klipr.”**
Run `supabase/schema.sql` (fresh) or `supabase/migration_v2.sql` (upgrade), verify `dashboard/.env.local`, then restart `npm run dev`.

**Dashboard shows “Run supabase/migration_v2.sql…”**
The v1 tables are reachable but the v2 Brain/QA tables are missing. Run `migration_v2.sql` (and `migration_v3.sql` for `story_score`); the dashboard keeps working with empty Brain and Controller feeds until you do.

**Ideas show `story_score` as 0 / scoring is not persisted**
Run `supabase/migration_v3.sql`. Until then the scout still scores in Python and retries inserts without the column, but stored rows have no score and Top-N curation falls back to velocity.

**`relation "public.settings" does not exist`**
The schema was not applied to the same project as `SUPABASE_URL`.

**`Unrecognized option 'filter_complex_script'`**
Update Klipr: `render.py` now uses inline `-filter_complex` first, then `-/filter_complex`, then the legacy script option. If `subtitles` is missing, install a full FFmpeg build with libass.

**Every render is rejected by QA**
Open **Brain & Controller → QA Controller feed**. The reason lists the exact failed check. The most common causes are a missing audio stream, a duration outside 12–58 s, or an LLM/heuristic score under 70.

**LLM returns 404**
Check `LLM_BASE_URL`; it should be the provider root (`.../v1` or `.../openai`), not the full `/chat/completions` path. Klipr normalizes both. Provider model IDs are retired regularly (for example Groq's `llama-3.3-70b-versatile`); when that happens Klipr logs the exact response body, queries the provider's `/models` endpoint, and retries with a chat model the key can actually use. The first generation in a process pays that discovery round-trip; later generations reuse the cached result. Add `GROQ_API_KEY` and/or `GEMINI_API_KEY` for cross-provider fallback.

**Pollinations returns HTTP 402**
`flux` is no longer free. Keep `POLLINATIONS_MODEL=turbo` (the default); Klipr sends a dark-cinematic art prompt and falls through to Wikimedia Commons and then a generated gradient plate if `turbo` is unavailable.

**Reddit returns 403 / 429**
Klipr no longer calls Reddit's `.json` endpoints (they now 403 anonymous clients). It reads the public `https://www.reddit.com/r/{subreddit}/.rss` feed with a realistic browser User-Agent, falls back across the `hot.rss` and `hot/.rss` path variants, and honours 429 `Retry-After` with a short backoff. If a shared IP is throttled, the scout continues with YouTube and Google News and retries Reddit on the next pass. RSS exposes no vote/comment counts, so the radar uses hot-list rank and shows `Hot thread` instead of a fake upvote number.

**The Hindi story feels too short / long**
The cinematic writer targets **70–90 spoken Hindi words across exactly 6 scenes** (30–38 s at the default `+8%` rate). The 2D storybook writer targets **95–115 words across 6 scenes** (about 42–50 s at the slower `-10%` kathavachak rate). If a provider returns shorter scripts, use the built-in fallback writer by unsetting `LLM_BASE_URL`; both fallbacks pad with complete Hindi filler sentences and only trim whole sentences, so scenes never end mid-sentence.

**`ffmpeg: command not found` / producer fails at render**
Install FFmpeg and confirm `ffmpeg -version` works. On Windows, set `FFMPEG_BIN` / `FFPROBE_BIN` to the absolute `.exe` paths in `engine/.env` if they are not on `PATH`. Use **single quotes** in `.env`, because python-dotenv expands `\f`, `\b`, `\n` inside double-quoted Windows paths:
```dotenv
FFMPEG_BIN='C:\path\to\ffmpeg.exe'
FFPROBE_BIN='C:\path\to\ffprobe.exe'
```

**`faster-whisper` install fails or captions look mis-timed**
Use Python 3.10–3.12. `WHISPER_MODEL=base` is multilingual and auto-detects Hindi when `WHISPER_LANGUAGE` is blank; setting it to `en` will produce poor Hindi timings. On 3.13+ there may be no prebuilt wheels.

**No ideas appear in the radar**
Add at least one channel, make sure it has recent Shorts, and lower `VELOCITY_THRESHOLD` for testing. News and Reddit sources run even with no channels. If everything is `skipped`, lower `MIN_STORY_SCORE` (default 40) or inspect the `Low story score (NN/100)` reasons. Run `python scout.py --dry-run` to see discovery + scoring without writing.

**Everything is marked “Duplicate topic”**
That is the Central Brain working. Check `brain_memory`; clear rows for a niche (or use a different niche) if you want to re-test the same story.

**YouTube upload returns 401/403**
Reconnect YouTube; check that the OAuth client has the YouTube Data API enabled and your account is a test user. New projects may be limited to private uploads pending audit.

**Cron returns 401**
Send `Authorization: Bearer $CRON_SECRET` (or `?secret=`), and restart the dashboard after changing env vars.

**Slots look off by a few hours**
Slots are UTC by design. Convert your local times before entering them, or change them in `settings.posting_slots`.

**Supabase free project paused**
Free projects pause after inactivity. Open the Supabase dashboard and restore the project.

---

## Operational notes

- Run exactly **one** worker for predictable daily counting; multiple workers are safe but may race on the same queued idea.
- Deep Scout is **two-stage**: wide discovery scores every candidate 0–100, then daily curation produces only the top 4–5 and marks the rest `skipped` with a score/duplicate reason.
- The worker counts drafts created **today in UTC** against `settings.daily_limit` (clamped to 1–5) and pulls the highest `story_score` queued idea first.
- The Central Brain dedupes by normalized, order-insensitive topic hash scoped per niche, so paraphrased headlines still collide.
- QA runs **before** Storage upload. Blocked drafts intentionally have `video_url = null` and a `controller_logs` audit row.
- The `drafts` bucket is public for direct `<video>` playback; writes require the service role.
- OAuth tokens live in `settings.youtube_tokens` (JSONB). Disconnecting deletes them.
- Rendered MP4s also remain locally under `engine/output/` for inspection.

---

## License

No license file is included. Add one before distributing or accepting contributions.

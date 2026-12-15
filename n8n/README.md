# Klipr automation

Start the local API from `C:\Klipr`:

```powershell
.\engine\.venv\Scripts\python.exe .\engine\api_server.py
```

Import `klipr_autopilot_workflow.json` into n8n, test once, then activate it.
The four-hour schedule calls scout once, produces the highest-scoring queued
idea, and emits a Hindi draft notification with the MP4 path and dashboard link.
The draft is saved by the existing producer, so it appears in the dashboard's
live draft feed. YouTube scheduling follows the existing dashboard settings.
The final n8n node records the notification in the execution output; it does not
send email or a chat message.

Run this automation instead of `worker.py` to avoid two independent producers.
The API serializes scout/produce jobs and returns HTTP 409 while one is running;
health stays responsive. It uses the existing `engine/.env` and Supabase setup.

| Request | Result |
| --- | --- |
| `GET /health` | Health and busy flag |
| `POST /scout` with `{}` | Newly discovered ideas still queued after curation |
| `POST /produce` with `{}` | Highest-scoring queued idea |
| `POST /produce` with `{"idea_id": 123}` | Specific queued idea |

Production returns `draft_id`, `draft_status`, `mp4_path`, `video_url` and title.
An empty queue returns `status: idle`; QA rejection retains a local MP4 with
`draft_status: rejected`. HTTP errors fail the n8n execution rather than emitting
a success notification. Automatic POST retries are disabled to avoid duplicate jobs.

The workflow URLs use `KLIPR_ENGINE_URL` when set and fall back to
`http://127.0.0.1:8001` on Windows. `docker-compose.yml` sets
`KLIPR_ENGINE_URL=http://klipr-engine:8001`, so the same workflow works inside
the n8n container. The engine's built-in autopilot also runs without n8n.
Set the final node's dashboard URL to your Vercel dashboard address.

## Local craft settings

`animated_2d` defaults to local paper cutouts with Devanagari captions. It needs
Playwright Chromium, FFmpeg and a Hindi font; frame rendering makes no API calls.
The existing script, voice and database stages retain their own integrations.

```dotenv
WEB_AI_BACKDROPS=false
HORDE_ENABLED=false
CAPTION_FONT=Nirmala UI
```

Use `Noto Sans Devanagari` on Linux. To opt into illustrated plates set
`WEB_AI_BACKDROPS=true`: Cloudflare Workers AI is first when both `CF_ACCOUNT_ID`
and `CF_API_TOKEN` are configured, followed by Gemini, HF and Pollinations.

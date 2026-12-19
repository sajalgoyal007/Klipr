"""Bounded live API checks. Output contains only provider, HTTP status and verdict."""
import base64
import tempfile
from pathlib import Path

import requests

from config import CFG
from v2_audio import _interaction_payload, _extract_interaction_audio, _write_audio_bytes
from v2_visuals import build_flux_multipart, extract_image_bytes


def main():
    failures = 0
    results = []
    report_path = Path(__file__).resolve().parents[1] / ".gravitas/sessions/autonomous-studio/smoke-status.txt"

    def check(name, call, validate):
        nonlocal failures
        response = None
        try:
            response = call()
            ok = response.status_code == 200 and bool(validate(response))
        except Exception:
            ok = False
        status = response.status_code if response is not None else "unavailable"
        line = f"{name}: HTTP {status} {'PASS' if ok else 'FAIL'}"
        print(line, flush=True)
        results.append(line)
        if report_path.parent.exists():
            report_path.write_text("\n".join(results), encoding="utf-8")
        failures += not ok
        return response if ok else None

    gemini_headers = {"x-goog-api-key": CFG.gemini_api_key}
    check("gemini-3.5-flash-lite", lambda: requests.post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
        headers=gemini_headers, json={"system_instruction": {"parts": [{"text": "Return JSON only."}]},
        "contents": [{"role": "user", "parts": [{"text": 'Return {"ok":true}.'}]}],
        "generationConfig": {"responseMimeType": "application/json", "thinkingConfig": {"thinking_level": "minimal"}}},
        timeout=90), lambda r: r.json().get("candidates"))
    groq_headers = {"Authorization": f"Bearer {CFG.groq_api_key}"}
    check("openai/gpt-oss-120b", lambda: requests.post(
        "https://api.groq.com/openai/v1/chat/completions", headers=groq_headers,
        json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": 'Return {"ok":true}'}],
              "max_tokens": 128, "response_format": {"type": "json_schema", "json_schema": {
                  "name": "smoke", "strict": True, "schema": {"type": "object", "additionalProperties": False,
                  "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}}}}, timeout=90),
        lambda r: r.json().get("choices"))
    files, headers = build_flux_multipart("Historical illustration of an Indian satellite beside a wooden bullock cart in an open field")
    check("flux-2-klein-4b multipart", lambda: requests.post(
        f"https://api.cloudflare.com/client/v4/accounts/{CFG.cf_account_id}/ai/run/@cf/black-forest-labs/flux-2-klein-4b",
        files=files, headers=headers, timeout=120), extract_image_bytes)
    voice = check("gemini-3.8-flash-tts v1beta", lambda: requests.post(
        "https://generativelanguage.googleapis.com/v1beta/interactions", headers=gemini_headers,
        json=_interaction_payload("यह एक छोटा परीक्षण है।", "gemini-3.8-flash-tts", "Kore"), timeout=120),
        lambda r: _extract_interaction_audio(r.json()))
    with tempfile.TemporaryDirectory(prefix="klipr_smoke_") as root:
        audio = Path(root) / "probe.wav"
        if voice is not None:
            _write_audio_bytes(_extract_interaction_audio(voice.json()), audio, CFG)
        if audio.exists():
            with audio.open("rb") as handle:
                check("whisper-large-v3", lambda: requests.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions", headers=groq_headers,
                    files={"file": ("probe.wav", handle, "audio/wav")}, data={"model": "whisper-large-v3",
                    "response_format": "verbose_json", "timestamp_granularities[]": "word", "language": "hi"},
                    timeout=90), lambda r: r.json().get("words"))
        else:
            print("whisper-large-v3: FAIL (TTS prerequisite)")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

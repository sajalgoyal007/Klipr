FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8001 \
    FFMPEG_BIN=ffmpeg \
    FFPROBE_BIN=ffprobe \
    CAPTION_FONT="Noto Sans Devanagari"

# Cloud tiers are CPU/memory constrained: low-memory mode is the safe default
# so Chromium capture is serialized, Whisper is skipped, and frames are captured
# at 540x960 @ 20fps before FFmpeg upscales to 1080x1920. Override with
# --build-arg LOW_MEMORY_MODE=false for a high-memory local build.
ARG LOW_MEMORY_MODE=true
ENV LOW_MEMORY_MODE=${LOW_MEMORY_MODE}

# ffmpeg for rendering; Noto fonts keep Devanagari captions crisp on Linux.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        fontconfig \
        libass9 \
        libharfbuzz0b \
        fonts-noto-core \
        fonts-noto-extra \
        fonts-noto-color-emoji \
        ca-certificates \
    && fc-match "Noto Sans Devanagari:bold" \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY engine/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium

COPY engine/ ./

RUN mkdir -p /app/output /app/.work

EXPOSE $PORT

CMD ["python", "api_server.py"]

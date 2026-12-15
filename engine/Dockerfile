FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8001 \
    FFMPEG_BIN=ffmpeg \
    FFPROBE_BIN=ffprobe \
    CAPTION_FONT="Noto Sans Devanagari"

# Render's 512MB tier: build with --build-arg LOW_MEMORY_MODE=true (or set the
# env at runtime) to serialize Chromium capture and skip the Whisper model.
ARG LOW_MEMORY_MODE=false
ENV LOW_MEMORY_MODE=${LOW_MEMORY_MODE}

# ffmpeg for rendering; Noto fonts keep Devanagari captions crisp on Linux.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        fonts-noto-core \
        fonts-noto-extra \
        fonts-noto-color-emoji \
        ca-certificates \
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

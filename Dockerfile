FROM python:3.11-slim-bookworm AS builder
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

# yt-dlp needs a JavaScript runtime to solve YouTube's player signatures.
# Without one it silently drops formats and, on many videos, everything.
# Deno is a single static binary, so it is copied straight from its image
# instead of adding a whole Node toolchain to the final layer.
FROM denoland/deno:bin-2.4.5 AS deno

FROM python:3.11-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SANA_MANAGED_DEPLOYMENT=1 \
    SESSION_DIR=/data
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
COPY --from=builder /wheels /wheels
COPY requirements.txt .
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt && pip check && rm -rf /wheels
COPY main.py config.py VERSION ./
COPY core/ core/
COPY database/ database/
COPY helpers/ helpers/
COPY plugins/ plugins/
COPY assets/ assets/
RUN mkdir -p /data downloads cache sana_cache && \
    deno --version && \
    python -m compileall -q main.py config.py core database helpers plugins && \
    python -c "import config; print('missing config keys:', config.Config.missing_required())" && \
    python -c "from helpers.youtube import YouTubeProvider as Y; print('js runtime:', Y.js_runtime())"
CMD ["python", "main.py"]

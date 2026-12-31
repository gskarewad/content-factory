FROM python:3.10-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app \
    PATH="/app/bin:${PATH}"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-dejavu-core \
    libgomp1 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY config/requirements-lock.txt /app/config/requirements-lock.txt

RUN python -m pip install --no-cache-dir \
    -r /app/config/requirements-lock.txt

COPY . /app

RUN mkdir -p /app/bin \
    && ln -sf /usr/bin/ffmpeg /app/bin/ffmpeg \
    && ln -sf /usr/bin/ffprobe /app/bin/ffprobe

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import pipeline"]

CMD ["python", "scripts/run_pipeline.py"]

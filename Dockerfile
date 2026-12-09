# PrixMalin — image de production (API + interface web + Chromium pour les scrapers).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PRIXMALIN_ENV=production \
    PRIXMALIN_HOST=0.0.0.0 \
    PRIXMALIN_PORT=8000 \
    PRIXMALIN_DATA_DIR=/data

WORKDIR /app

COPY requirements.txt .
# libatomic1: needed by the Node.js driver bundled with Playwright.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && pip install -r requirements.txt \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 prixmalin \
    && mkdir -p /data \
    && chown prixmalin:prixmalin /data

COPY backend ./backend
COPY frontend ./frontend

USER prixmalin
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"]

CMD ["python", "-m", "backend.main"]

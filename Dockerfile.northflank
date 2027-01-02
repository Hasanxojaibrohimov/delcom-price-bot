FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONMALLOC=malloc \
    MALLOC_ARENA_MAX=2 \
    LOW_MEMORY_MODE=1 \
    V7_LOCAL_ONLY=1 \
    DATA_DIR=/tmp/aidelcom_data \
    PORT=8080

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
    tesseract-ocr \
    tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-northflank.txt .
RUN pip install --no-cache-dir -r requirements-northflank.txt

ARG NORTHFLANK_GIT_COMMIT_SHA=""
ARG BUILD_COMMIT_SHA=""
ENV BUILD_COMMIT_SHA=${NORTHFLANK_GIT_COMMIT_SHA:-$BUILD_COMMIT_SHA}

COPY smart_cache.py exporters.py ai_router.py antigravity_agent.py pc_builder.py catalog.py delcom_sync.py bot.py miniapp_db.py miniapp_routes.py ./
COPY specs_extractor.py card_renderer.py product_cards_db.py image_finder.py zero_token_search.py tg_bot_api.py failover_lease.py failover_sync.py northflank_standby.py ./
COPY v6 ./v6
COPY web ./web
COPY bundled_data ./bundled_data
COPY data_seed ./data_seed

RUN mkdir -p /tmp/aidelcom_data/cards /tmp/aidelcom_data/backups && \
    chmod -R 777 /tmp/aidelcom_data && \
    date -u +"%Y-%m-%dT%H:%M:%SZ" > /app/.build_timestamp

USER 65534:65534
EXPOSE 8080
CMD ["python", "/app/northflank_standby.py"]

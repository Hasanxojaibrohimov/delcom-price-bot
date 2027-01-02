FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
    libgomp1 \
    tesseract-ocr \
    tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

ARG RAILWAY_GIT_COMMIT_SHA=""
ARG RAILWAY_GIT_BRANCH=""
ARG RAILWAY_DEPLOYMENT_ID=""
ENV BUILD_COMMIT_SHA=${RAILWAY_GIT_COMMIT_SHA}
ENV BUILD_GIT_BRANCH=${RAILWAY_GIT_BRANCH}
ENV BUILD_DEPLOYMENT_ID=${RAILWAY_DEPLOYMENT_ID}

COPY smart_cache.py exporters.py ai_router.py antigravity_agent.py pc_builder.py catalog.py delcom_sync.py bot.py miniapp_db.py miniapp_routes.py ./
COPY promotions.py specs_extractor.py card_renderer.py product_cards_db.py image_finder.py zero_token_search.py tg_bot_api.py failover_lease.py failover_sync.py northflank_standby.py ./
COPY v6 ./v6
COPY web ./web
COPY bundled_data ./bundled_data
COPY data_seed ./data_seed
RUN mkdir -p /app/data/cards /app/data/backups && date -u +"%Y-%m-%dT%H:%M:%SZ" > /app/.build_timestamp

ENV V7_LOCAL_ONLY=1
CMD ["python", "bot.py"]

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-dejavu-core \
    tesseract-ocr \
    tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY smart_cache.py exporters.py ai_router.py pc_builder.py catalog.py delcom_sync.py bot.py miniapp_db.py miniapp_routes.py ./
COPY specs_extractor.py card_renderer.py product_cards_db.py image_finder.py zero_token_search.py tg_bot_api.py ./
COPY v6 ./v6
COPY web ./web
COPY bundled_data ./bundled_data
COPY data_seed ./data_seed
RUN mkdir -p /app/data/cards /app/data/backups

CMD ["python", "bot.py"]

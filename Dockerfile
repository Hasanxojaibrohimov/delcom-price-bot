FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data

# Lightweight local OCR (Tesseract eng+rus) & clean fonts for Pillow product cards
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-rus \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ai_router.py pc_builder.py catalog.py bot.py miniapp_db.py miniapp_routes.py ./
COPY v6 ./v6
COPY web ./web
RUN mkdir -p /app/data /app/data/backups /app/data/cards

CMD ["python", "bot.py"]

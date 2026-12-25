FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data

RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY smart_cache.py exporters.py ai_router.py pc_builder.py catalog.py bot.py miniapp_db.py miniapp_routes.py ./
COPY web ./web
COPY bundled_data ./bundled_data
RUN mkdir -p /app/data

CMD ["python", "bot.py"]

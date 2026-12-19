FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Kyiv \
    DB_PATH=/app/data/busstats.db \
    LOG_DIR=/app/data/logs

RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY busstats ./busstats

RUN mkdir -p /app/data

CMD ["python", "-m", "busstats"]

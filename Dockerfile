# Filewise backend + pages, for Render (or any Docker host).
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer libreoffice-calc libreoffice-impress ghostscript ffmpeg fonts-dejavu \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt gunicorn
COPY . .
ENV CONVERTER_DATA_DIR=/app/data CONVERTER_COOKIE_SECURE=1 CONVERTER_BEHIND_PROXY=1 PYTHONUNBUFFERED=1
# one worker (the cleanup thread and SQLite live in it), threads for parallel requests, long timeout for big conversions
CMD gunicorn -w 1 --threads 8 --timeout 600 -b 0.0.0.0:${PORT:-5050} "backend.app:create_app()"

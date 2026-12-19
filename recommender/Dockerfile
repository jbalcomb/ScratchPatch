FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    RECOMMENDER_HOME=/data \
    SPOTIFY_TOKEN_FILE=/secrets/spotify-token.json \
    GOOGLE_DRIVE_TOKEN_FILE=/secrets/google-drive-token.json
# ffmpeg and tesseract: reading lists from phone screen recordings (screens import)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY src/ src/
CMD ["python", "-m", "recommender", "run"]

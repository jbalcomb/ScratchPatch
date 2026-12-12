FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    RECOMMENDER_HOME=/data \
    SPOTIFY_TOKEN_FILE=/secrets/spotify-token.json
WORKDIR /app
COPY src/ src/
CMD ["python", "-m", "recommender", "spotify", "run"]

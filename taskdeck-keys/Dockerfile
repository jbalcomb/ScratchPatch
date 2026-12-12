FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TASKDECK_KEYS_HOME=/data
WORKDIR /app
COPY keys_service ./keys_service
CMD ["python", "-m", "keys_service", "serve", "--host", "127.0.0.1", "--port", "8102"]

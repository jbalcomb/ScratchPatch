FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app/src CROSSMESS_CONFIG=/config
RUN pip install --no-cache-dir cryptography==50.0.2 nats-py==2.17.0 nkeys==0.2.1
COPY deploy/fetch-nats.py /tmp/fetch-nats.py
RUN python /tmp/fetch-nats.py 2.15.3 32e18c1e78d7ef4f86e483070eef3abb2647c3d4d67e29668077c7ad81da0797 /usr/local/bin/nats-server \
    && chmod 0755 /usr/local/bin/nats-server && rm /tmp/fetch-nats.py
WORKDIR /app
COPY src ./src
CMD ["python", "-m", "crossmess", "--help"]

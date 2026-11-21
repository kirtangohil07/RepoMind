FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

COPY shared/ /app/shared/
COPY worker/requirements.txt /app/worker/requirements.txt
RUN pip install --no-cache-dir -r /app/worker/requirements.txt

ENV PYTHONPATH=/app/shared:/app/worker
ENV CACHE_DIR=/app/cache
RUN mkdir -p /app/cache

COPY worker/ /app/worker/

CMD ["python", "-m", "app.main"]

# All-in-one backend image for small/free hosts (e.g. Render free tier): runs the API plus the
# indexer and reviewer workers in one container. The Docker Compose stack keeps them separate.
FROM python:3.12-slim

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git curl && rm -rf /var/lib/apt/lists/*

COPY api/requirements.txt /tmp/req-api.txt
COPY worker/requirements.txt /tmp/req-worker.txt
COPY reviewer/requirements.txt /tmp/req-reviewer.txt
RUN pip install --no-cache-dir -r /tmp/req-api.txt -r /tmp/req-worker.txt -r /tmp/req-reviewer.txt

COPY shared/ /app/shared/
COPY api/ /app/api/
COPY worker/ /app/worker/
COPY reviewer/ /app/reviewer/
COPY deploy/render/start.sh /app/start.sh
RUN sed -i 's/\r$//' /app/start.sh && chmod +x /app/start.sh && mkdir -p /app/cache

ENV CACHE_DIR=/app/cache PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["/app/start.sh"]

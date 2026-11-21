FROM python:3.12-slim

WORKDIR /app

COPY shared/ /app/shared/
COPY reviewer/requirements.txt /app/reviewer/requirements.txt
RUN pip install --no-cache-dir -r /app/reviewer/requirements.txt

ENV PYTHONPATH=/app/shared:/app/reviewer
ENV CACHE_DIR=/app/cache

COPY reviewer/ /app/reviewer/

CMD ["python", "-m", "app.main"]

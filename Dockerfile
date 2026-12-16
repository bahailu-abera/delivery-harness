FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install -r requirements.txt

RUN groupadd --gid 10001 harness \
    && useradd --uid 10001 --gid 10001 \
        --create-home harness \
    && mkdir -p /data \
    && chown harness:harness /data /app

COPY --chown=harness:harness src/ ./src/
COPY --chown=harness:harness templates/ ./templates/

USER harness

EXPOSE 8000

CMD ["python", "-m", "delivery_harness.main"]

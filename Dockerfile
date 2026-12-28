FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

# Install Node.js 20 + git so target repositories with JS/TS frontends can build inside the runner.
RUN apt-get update && apt-get install -y --no-install-recommends curl git ca-certificates \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/blast-radius-swarm

COPY pyproject.toml README.md ./
COPY swarm ./swarm
COPY app ./app

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && playwright install chromium

EXPOSE 8080

CMD ["sh", "-c", "uvicorn app.webhook_server:app --host 0.0.0.0 --port ${PORT:-8080}"]

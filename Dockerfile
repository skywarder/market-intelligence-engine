# ---------- builder ----------
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install dependencies first (cached layer)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application code
COPY src/ src/
COPY alembic/ alembic/
COPY alembic.ini ./

# Install the project itself
RUN uv sync --frozen --no-dev

# ---------- runtime ----------
FROM python:3.12-slim AS runtime

RUN groupadd -g 1000 mie && useradd -u 1000 -g mie -m mie

WORKDIR /app

# Copy virtualenv and application from builder
COPY --from=builder /app/.venv .venv
COPY --from=builder /app/src src
COPY --from=builder /app/alembic alembic
COPY --from=builder /app/alembic.ini alembic.ini

# RDS CA certificate
RUN mkdir -p certs && \
    python -c "import urllib.request; urllib.request.urlretrieve('https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem', 'certs/rds-ca.pem')" && \
    chmod 644 certs/rds-ca.pem

# Session directory for Telethon
RUN mkdir -p /app/sessions && chown mie:mie /app/sessions

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER mie

# Hosted lane-coder web checker, HTTP review API, and remote MCP endpoint.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# lua5.1 provides luac5.1, lua-check provides luacheck, and git is used for shallow GitHub clones.
RUN apt-get update \
    && apt-get install -y --no-install-recommends lua5.1 lua-check git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY lanes ./lanes

# ruff is pinned so image rebuilds stay reproducible. /app stays owned by root and is only
# readable (not writable) by appuser, so a checker subprocess cannot overwrite application code.
RUN pip install --no-cache-dir . "ruff==0.17.8" \
    && useradd --create-home --shell /usr/sbin/nologin appuser \
    && chown -R root:root /app \
    && chmod -R a+rX /app

USER appuser

ENV LANE_CODER_DEFAULT_LANE=general-python \
    PORT=8080

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8080') + '/healthz', timeout=4)" || exit 1

CMD ["sh", "-c", "lane-coder serve --host 0.0.0.0 --port ${PORT:-8080}"]

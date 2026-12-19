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

RUN pip install --no-cache-dir . ruff \
    && useradd --create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app

USER appuser

ENV LANE_CODER_DEFAULT_LANE=wow-forever-addon \
    PORT=8080

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8080') + '/healthz', timeout=4)" || exit 1

CMD ["sh", "-c", "lane-coder serve --host 0.0.0.0 --port ${PORT:-8080}"]

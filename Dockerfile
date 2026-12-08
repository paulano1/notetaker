# Notetaker hub for any machine you own: a server, a NAS, a Raspberry Pi (arm64), a cloud VM.
# Speech-to-text and the board run here; your devices connect over your private network.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg nodejs npm ca-certificates tini \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code --no-fund --no-audit \
    && (npm install -g @openai/codex --no-fund --no-audit || echo "codex CLI not installed (optional)")

RUN useradd --create-home --uid 10001 notetaker
WORKDIR /app
COPY pyproject.toml README.md ./
COPY notetaker ./notetaker
RUN pip install --no-cache-dir ".[host,s3]"

COPY docker/entrypoint.sh /usr/local/bin/notetaker-entrypoint
RUN chmod 755 /usr/local/bin/notetaker-entrypoint && mkdir -p /data && chown notetaker /data
USER notetaker
ENV NOTETAKER_HOME=/data NOTETAKER_CONFIG=/data/config.json PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8770
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8770/healthz', timeout=4).status == 200 else 1)"
ENTRYPOINT ["tini", "--", "notetaker-entrypoint"]
CMD ["notetaker", "remote"]

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PUID=99 PGID=100
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ffmpeg gosu tini \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && python -m pip uninstall -y pip && rm -rf /usr/local/lib/python3.12/ensurepip
COPY app ./app
COPY LICENSE THIRD_PARTY.md ./
COPY docker-entrypoint.sh /usr/local/bin/encodeharbor-entrypoint
RUN chmod +x /usr/local/bin/encodeharbor-entrypoint && mkdir -p /config /input /output /work
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)"
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/encodeharbor-entrypoint"]
CMD ["python", "-m", "app.server"]

FROM python:3.13-alpine

# Owned by the app's user, so a new volume mounted here is writable too.
RUN adduser -D -u 1000 app && mkdir /data && chown app:app /data
WORKDIR /app
COPY fetch.py ./
COPY web ./web

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8787 \
    XDG_CACHE_HOME=/data/cache XDG_CONFIG_HOME=/data/config XDG_STATE_HOME=/data/state
USER app
VOLUME /data
EXPOSE 8787
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
  CMD wget -q -O /dev/null "http://127.0.0.1:$PORT/healthz" || exit 1
CMD ["python3", "web/server.py"]

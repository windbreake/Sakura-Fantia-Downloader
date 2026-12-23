FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FANTIA_DATA_DIR=/data \
    FANTIA_DOWNLOAD_ROOT=/downloads \
    FANTIA_HOST=0.0.0.0 \
    FANTIA_PORT=8787

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY fantia_sakura ./fantia_sakura
COPY webapp.py ./

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin sakura \
    && mkdir -p /data /downloads \
    && chown -R sakura:sakura /data /downloads

USER sakura
VOLUME ["/data", "/downloads"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=3)"

CMD ["python", "-m", "fantia_sakura"]

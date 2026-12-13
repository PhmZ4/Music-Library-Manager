# Music-Library-Manager — image application
# Docs : docs/architecture/03-infrastructure-docker.md
FROM python:3.12-slim

# Dépendances système : sacd_extract (compilé) + ffmpeg (mesure LRA / décodage DSD) + utilitaires
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libssl-dev pkg-config git ca-certificates sqlite3 ffmpeg \
    && git clone --depth 1 https://github.com/urosz/sacd_extract.git /tmp/sacd \
    && make -C /tmp/sacd \
    && cp /tmp/sacd/sacd_extract /usr/local/bin/sacd_extract \
    && rm -rf /tmp/sacd /var/lib/apt/lists/*

# Application
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY src/ /app/src/

# Utilisateur dédié
RUN useradd -u 1000 -m appuser \
    && mkdir -p /data /music \
    && chown -R appuser /data /music

USER appuser
WORKDIR /app

EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/admin/sante', timeout=5)"

CMD ["python", "-m", "mlm"]

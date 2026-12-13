# Music-Library-Manager — image application
# Docs : docs/architecture/03-infrastructure-docker.md
FROM python:3.12-slim

# Dépendances système : sacd_extract (compilé, build CMake) + ffmpeg (mesure LRA / décodage DSD) + utilitaires
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake libssl-dev libxml2-dev pkg-config git ca-certificates sqlite3 ffmpeg \
    && git clone --depth 1 https://github.com/Sound-Linux-More/sacd-extract.git /tmp/sacd \
    && cmake -S /tmp/sacd -B /tmp/sacd/build \
    && cmake --build /tmp/sacd/build -j"$(nproc)" \
    && install "$(find /tmp/sacd/build -name sacd_extract -type f | head -1)" /usr/local/bin/sacd_extract \
    && rm -rf /tmp/sacd /var/lib/apt/lists/*

# Application
ENV PYTHONPATH=/app/src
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

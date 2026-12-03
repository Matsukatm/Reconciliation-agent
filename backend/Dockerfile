FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 curl && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 app
WORKDIR /srv/backend
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data/uploads && chown -R app:app /data /srv/backend
USER app
ENV UPLOAD_DIR=/data/uploads
EXPOSE 5000
HEALTHCHECK --interval=15s --timeout=5s --retries=5 CMD curl -fs http://localhost:5000/api/health || exit 1
CMD ["gunicorn", "-b", "0.0.0.0:5000", "-w", "3", "--access-logfile", "-", "wsgi:app"]

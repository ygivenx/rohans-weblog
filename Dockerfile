# Dockerfile for Django weblog + Dagu job scheduler
FROM ghcr.io/dagucloud/dagu:2.28.1 AS dagu-bin

FROM python:3.12-slim

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install system dependencies (postgresql-client for pg_dump/psql, tzdata for IANA timezones)
RUN apt-get update && apt-get install -y \
    postgresql-client \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

# Copy statically linked Dagu binary for the job scheduler service
COPY --from=dagu-bin /usr/local/bin/dagu /usr/local/bin/dagu

# Set work directory
WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy project files
COPY . .

# Collect static files
RUN python manage.py collectstatic --noinput

# Create non-root user and runtime directories
RUN useradd -m -u 1000 django && \
    mkdir -p /app/.cache/hackerstack /var/lib/dagu /backups && \
    chown -R django:django /app /var/lib/dagu /backups
USER django

# Expose port
EXPOSE 8000

# Run gunicorn
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--preload", "--worker-class", "gthread", "--workers", "3", "--threads", "2", "--timeout", "60", "--max-requests", "1000", "--max-requests-jitter", "100", "rohans_weblog.wsgi:application"]

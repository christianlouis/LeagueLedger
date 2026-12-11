FROM python:3.13

WORKDIR /app

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libc-dev default-libmysqlclient-dev && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Copy requirements first to leverage Docker cache
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Unprivileged runtime user (fixed UID so volume permissions are predictable)
RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

# Copy application code (see .dockerignore: no .git, .env, tests, uploads)
COPY --chown=root:root . .

# The only path the app writes to at runtime: user uploads
RUN mkdir -p /app/app/static/uploads/profile_pictures && \
    chown -R app:app /app/app/static/uploads

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

USER app

EXPOSE 8000

# 1. Schema migrations (Alembic, issue #218) as their own step: a failure stops
#    the container before the app serves anything. Runs inside the startup
#    probe window; a database lock (MySQL GET_LOCK / PostgreSQL advisory lock)
#    serialises pods starting at the same time.
# 2. Production server: no --reload (that is a dev-only file watcher, see docker-compose.yml).
#    Behind a reverse proxy, set FORWARDED_ALLOW_IPS to the proxy's address.
CMD ["sh", "-c", "python -m app.migrate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1}\" --workers ${WEB_CONCURRENCY:-1}"]

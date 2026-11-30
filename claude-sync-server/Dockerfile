FROM python:3.12-slim

# git + ssh client are needed for the optional git backup (SYNC_GIT_BACKUP_REPO)
RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server/ ./server/

ENV SYNC_DATA_DIR=/data \
    GIT_AUTHOR_NAME="Claude Sync Server" GIT_AUTHOR_EMAIL="claude-sync-server@localhost" \
    GIT_COMMITTER_NAME="Claude Sync Server" GIT_COMMITTER_EMAIL="claude-sync-server@localhost"

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000"]

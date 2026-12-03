# Daily NAS (SMB) backup of the sync server's data - see nas_backup.py
FROM python:3.12-slim
RUN pip install --no-cache-dir -q smbprotocol==1.15.0 tzdata
COPY nas_backup.py /app/nas_backup.py
WORKDIR /app
CMD ["python", "-u", "nas_backup.py", "schedule"]

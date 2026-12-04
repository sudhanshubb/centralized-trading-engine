# The engine as a container, for a cloud service that sleeps between visitors (Google Cloud Run).
# In plain words: a small Linux box with Python, the engine and the recorded MOCK file. Nothing secret goes in.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    CTE_MODE=cloud \
    CTE_DB_PATH=/tmp/engine.sqlite3
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY engine engine
COPY dashboard dashboard
COPY data/replay data/replay
COPY run.py .
USER nobody
# Cloud Run tells the container which port to listen on through $PORT.
CMD ["sh", "-c", "exec uvicorn --factory engine.cloud:build --host 0.0.0.0 --port ${PORT:-8080} --log-level warning"]

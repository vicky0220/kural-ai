FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    KURAL_DB_PATH=/app/data/kural.db

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir --upgrade pip && \
    python -m pip install --no-cache-dir -r requirements.txt && \
    python -c "import uvicorn, fastapi; print('Dependencies verified OK')"

COPY kirana_kb.py ledger.py whatsapp_builder.py voice_pipeline.py gemini_live.py main.py smoke_test.py ./
COPY static/ ./static/

RUN mkdir -p /app/data

EXPOSE 8080

CMD ["sh", "-c", "python -m uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}"]

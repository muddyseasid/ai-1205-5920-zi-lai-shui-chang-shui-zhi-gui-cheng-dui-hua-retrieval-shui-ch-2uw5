FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    WATER_RAG_DB_PATH=/app/var/water_plant_rag.db \
    WATER_RAG_PORT=8000

WORKDIR /app

COPY src /app/src
COPY docs /app/docs
COPY tests /app/tests
COPY configs /app/configs
COPY sample_data /app/sample_data
COPY README.md /app/README.md

RUN mkdir -p /app/var

EXPOSE 8000

CMD ["python3", "-m", "water_plant_rag.server", "--host", "0.0.0.0", "--port", "8000"]

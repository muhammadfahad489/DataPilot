FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATAPILOT_DATA_DIR=/app/data

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY datapilot ./datapilot
COPY docs_corpus ./docs_corpus
COPY eval ./eval
COPY ui ./ui
COPY docker/entrypoint-api.sh ./docker/entrypoint-api.sh

# Run as a normal user, not root.
RUN useradd --create-home --uid 1000 datapilot \
    && mkdir -p /app/data \
    && chown -R datapilot:datapilot /app \
    && chmod +x docker/entrypoint-api.sh
USER datapilot

EXPOSE 8000 8501
CMD ["./docker/entrypoint-api.sh"]

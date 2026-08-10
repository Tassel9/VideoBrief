FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY services/sag_retrieval/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY services /app/services

RUN useradd --create-home --uid 10001 sag && chown -R sag:sag /app
USER sag

EXPOSE 8091
CMD ["uvicorn", "services.sag_retrieval.app:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8091"]

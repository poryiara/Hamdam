FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-optional.txt ./
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir -r requirements-optional.txt

COPY app ./app
COPY scripts ./scripts
COPY tests ./tests

RUN useradd --create-home --uid 1000 hamdam \
    && mkdir -p /app/data \
    && chown -R hamdam:hamdam /app
USER hamdam

VOLUME ["/app/data"]
CMD ["python", "-m", "app.main"]

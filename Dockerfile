FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

WORKDIR /app

RUN groupadd --gid 10001 botgroup \
    && useradd --uid 10001 --gid botgroup --shell /usr/sbin/nologin --create-home botuser

COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

COPY src /app/src
COPY scripts /app/scripts

RUN mkdir -p /app/data \
    && chown -R botuser:botgroup /app \
    && chmod 700 /app/data

USER botuser

CMD ["python", "-m", "bot.main"]

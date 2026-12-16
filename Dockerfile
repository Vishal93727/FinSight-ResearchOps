FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --shell /usr/sbin/nologin app

WORKDIR /app
ARG PYTHON_EXTRAS=ml,pdf
COPY --chown=app:app pyproject.toml README.md ./
COPY --chown=app:app backend ./backend
COPY --chown=app:app src ./src
COPY --chown=app:app apps ./apps
COPY --chown=app:app migrations ./migrations
COPY --chown=app:app alembic.ini ./
RUN pip install --no-cache-dir ".[${PYTHON_EXTRAS}]"
RUN mkdir -p /app/data && chown -R app:app /app

USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8000"]

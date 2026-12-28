FROM python:3.12.10-slim-bookworm@sha256:fd95fa221297a88e1cf49c55ec1828edd7c5a428187e67b5d1805692d11588db

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps .
COPY alembic.ini ./
RUN groupadd --system aibm && useradd --system --gid aibm aibm \
    && mkdir -p /app/data /app/backups && chown aibm:aibm /app/data /app/backups
USER aibm
CMD ["uvicorn", "aibm.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]

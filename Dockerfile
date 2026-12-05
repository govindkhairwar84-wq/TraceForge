FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 traceforge

WORKDIR /app

COPY pyproject.toml README.md ./
COPY traceforge ./traceforge

RUN pip install --no-cache-dir '.[proxy]'

USER traceforge

EXPOSE 8080

ENTRYPOINT ["tf"]
CMD ["--version"]

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 cassetteagent

WORKDIR /app

COPY pyproject.toml README.md ./
COPY cassetteagent ./cassetteagent

RUN pip install --no-cache-dir '.[proxy]'

USER cassetteagent

EXPOSE 8080

ENTRYPOINT ["cassetteagent"]
CMD ["--version"]

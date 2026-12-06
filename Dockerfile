FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 agentcassette

WORKDIR /app

COPY pyproject.toml README.md ./
COPY agentcassette ./agentcassette

RUN pip install --no-cache-dir '.[proxy]'

USER agentcassette

EXPOSE 8080

ENTRYPOINT ["agentcassette"]
CMD ["--version"]

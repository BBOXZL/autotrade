FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY pyproject.toml README.md PRD.md ./
COPY autotrade ./autotrade
COPY docs ./docs
COPY tests ./tests

EXPOSE 8765

CMD ["python", "-m", "autotrade.cli", "--db", "data/autotrade.sqlite3", "serve", "--host", "0.0.0.0", "--port", "8765"]

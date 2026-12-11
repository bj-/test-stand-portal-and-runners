FROM python:3.12.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp RUN_OUTPUT=/results
COPY runners/api /app/runners/api
COPY examples/http-smoke/runner.py /app/examples/http-smoke/runner.py
ENTRYPOINT ["python", "-m", "runners.api"]

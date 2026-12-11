FROM python:3.12.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp RUN_OUTPUT=/results
COPY runners/mobile /app/runners/mobile
ENTRYPOINT ["python", "-m", "runners.mobile"]

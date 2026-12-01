# Keep the Python package and official browser image at the same version.
FROM mcr.microsoft.com/playwright/python:v1.64.1-noble
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp RUN_OUTPUT=/results
RUN pip install --no-cache-dir playwright==1.64.1
COPY runners/web /app/runners/web
ENTRYPOINT ["python", "-m", "runners.web"]

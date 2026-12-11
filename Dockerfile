ARG BASE_REGISTRY=docker.io/library
ARG DRAWIO_IMAGE=jgraph/drawio:32.7.4

FROM ${DRAWIO_IMAGE} AS drawio
WORKDIR /usr/local/tomcat/webapps/draw
RUN mkdir -p /tmp/portal-drawio && cp -a index.html favicon.ico shortcuts.svg js img images styles shapes stencils mxgraph math4 resources templates /tmp/portal-drawio/
COPY backend/portal/test_system_assets/editor-preconfig.js /tmp/portal-drawio/js/PreConfig.js

FROM ${BASE_REGISTRY}/node:24-alpine AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM ${BASE_REGISTRY}/python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app/backend
COPY versions.json /app/versions.json
COPY backend/ ./
RUN pip install --no-cache-dir .
COPY --from=ui /ui/dist /app/frontend/dist
COPY --from=drawio /tmp/portal-drawio /opt/portal/drawio
ENV PORTAL_STATIC=/app/frontend/dist
EXPOSE 8080
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn portal.main:app --host 0.0.0.0 --port 8080"]

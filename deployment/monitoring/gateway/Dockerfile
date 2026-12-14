FROM python:3.12-alpine
WORKDIR /app
COPY gateway/server.py /app/server.py
USER 65534:65534
EXPOSE 8080
CMD ["python", "-B", "/app/server.py"]

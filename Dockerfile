# One image for the Python services: setup, twin and replay.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY scripts scripts
COPY replay replay
COPY twin twin
COPY ml ml
COPY config config
COPY docker docker

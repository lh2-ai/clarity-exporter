FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
RUN useradd -u 1000 -m exporter && mkdir -p /data && chown exporter /data
COPY clarity_export.py .
USER exporter
VOLUME /data
# Tokens come from the environment: CLARITY_API_TOKEN or CLARITY_TOKEN_<NAME>.
ENTRYPOINT ["python", "clarity_export.py", "--out", "/data"]

FROM python:3.12-slim
ARG PUID=1027
ARG PGID=100
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/app/data TZ=Europe/Paris
COPY requirements.txt /tmp/
RUN pip install -r /tmp/requirements.txt
RUN (getent group ${PGID} || groupadd -g ${PGID} app) && \
    useradd -u ${PUID} -g ${PGID} -M -d /app -s /usr/sbin/nologin app
WORKDIR /app
COPY app ./app
COPY tests ./tests
COPY pytest.ini .
RUN mkdir -p /app/data && chown ${PUID}:${PGID} /app/data
USER ${PUID}:${PGID}
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]

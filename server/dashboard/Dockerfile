FROM python:3.13-slim

# Liberation Sans: metric-compatible with Arial (used for the layout previews)
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-liberation tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY app /app
WORKDIR /app

ENV PYTHONUNBUFFERED=1 TZ=Europe/Berlin
USER nobody
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"
CMD ["python", "server.py"]

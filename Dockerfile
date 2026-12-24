FROM python:3.13-slim

WORKDIR /app

# Install dependencies first, so Docker can reuse this layer when only code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY tests ./tests
COPY scripts ./scripts
COPY pytest.ini .

# The shutdown timeout closes open tracking streams, so a new deploy never hangs.
# Keep-alive must be longer than the hosting proxy's, or the proxy can hit a closed connection (502).
# Hosting platforms set $PORT; locally it falls back to 8000.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --timeout-graceful-shutdown 5 --timeout-keep-alive 75"]

FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    procps \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY services/api-gateway/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY services/api-gateway/ ./
COPY shared/ ./shared/

# Set Python path
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

ENV PYTHONPATH=/app:/app/services/api-gateway
CMD ["sh", "-c", "python -m alembic upgrade head && exec gunicorn main:app -w 2 -k uvicorn.workers.UvicornWorker -b [::]:8000 --access-logfile - --error-logfile -"]

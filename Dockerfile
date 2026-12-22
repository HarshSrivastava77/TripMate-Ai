# aviationstack-mcp requires Python 3.13
FROM python:3.13-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y \
    build-essential \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt

# Needed for the AviationStack flight tool (uvx)
RUN pip install --no-cache-dir uv

# Install it at build time so the first flight lookup has nothing to download
RUN uv tool install aviationstack-mcp

COPY . .

EXPOSE 8000

# Hosts such as Render set PORT; default to 8000 everywhere else
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}"]
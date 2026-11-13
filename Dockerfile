# Varro RAG in one container: the app, local embeddings and reranking on the CPU, and OCR.
#   docker compose up --build        then open http://localhost:8000
FROM python:3.11.10-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data \
    HF_HOME=/models \
    ANONYMIZED_TELEMETRY=False

# OpenCV, which the optional OCR uses, needs these two libraries.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# PyTorch's CPU build first: without it pip fetches the CUDA build, several GB larger.
RUN pip install torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt requirements-ocr.txt ./
RUN pip install -r requirements.txt -r requirements-ocr.txt

COPY app ./app
COPY static ./static
COPY samples ./samples

# Never root. /data (documents, database) and /models (downloaded models) are volumes.
RUN useradd --create-home --uid 10001 varro \
    && mkdir -p /data /models \
    && chown varro:varro /data /models
USER varro

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=4)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

# FROM python:3.11-slim-bullseye

FROM python:3.11-bullseye

WORKDIR /app

# Model caches live here — NOT under the /app/data volume mount
ENV HF_HOME=/app/models/hf_cache
ENV SENTENCE_TRANSFORMERS_HOME=/app/models/st_cache

COPY requirements.txt .
RUN pip install --no-cache-dir --timeout 300 -r requirements.txt

# Pre-bake ML models into the image so the container starts instantly.
# These layers are cached as long as requirements.txt doesn't change.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"
RUN python -c "from docling.document_converter import DocumentConverter; DocumentConverter()"

# libxcb1 is required by Docling's PDF rendering pipeline even in headless mode
RUN apt-get update && apt-get install -y --no-install-recommends libxcb1 && rm -rf /var/lib/apt/lists/*

# Application code — changes most often, keep last for layer cache efficiency
COPY src/ ./src/
COPY public/ ./public/

EXPOSE 3000
CMD ["uvicorn", "src.server:app", "--host", "0.0.0.0", "--port", "3000"]

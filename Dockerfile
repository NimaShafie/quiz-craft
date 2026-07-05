# QuizCraft Dockerfile
# Author: Nima Shafie

# python:3.12-slim (digest-pinned for reproducible, immutable builds)
FROM python@sha256:423ed6ab25b1921a477529254bfeeabf5855151dc2c3141699a1bfc852199fbf

WORKDIR /app

# System deps (curl needed for HEALTHCHECK)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Install Python deps first (layer caching) from the hash-pinned lockfile
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# Copy application
COPY . /app

# Create non-root user and set up Streamlit config directory
RUN addgroup --system quizcraft && adduser --system --ingroup quizcraft quizcraft \
    && mkdir -p /home/quizcraft/.streamlit \
    && chown -R quizcraft:quizcraft /app /home/quizcraft

COPY streamlit_config/config.toml /home/quizcraft/.streamlit/config.toml

# Drop privileges
USER quizcraft

# Streamlit default port
EXPOSE 8501
EXPOSE 8502

# Health check via Streamlit's built-in health endpoint
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -f http://localhost:8501/_stcore/health || exit 1

# Default: Version 1 (override with docker compose command)
CMD ["streamlit", "run", "src/quiz_craft.py", "--server.port=8501", "--server.address=0.0.0.0"]

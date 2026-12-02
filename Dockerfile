# CAD AI Editor - Production Docker image
# Repo layout is NESTED (backend/*.py, frontend/*.html); the image is built
# FLAT (/app/*.py, /app/frontend/*.html) because backend modules import each
# other flat (e.g. `from auth import ...`) and main.py serves ./frontend.
# Railway builds from this Dockerfile on the deploy branch.
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# System deps: Python, Qt (for ODA), xvfb (headless display)
RUN apt-get update && apt-get install -y \
    python3 python3-pip \
    xvfb \
    libopengl0 libgl1 \
    libxcb-cursor0 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps (nested: backend/requirements.txt)
COPY backend/requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt \
    && pip3 install --no-cache-dir gunicorn \
    && python3 -c "import pymupdf; print('pymupdf OK', pymupdf.__version__)" \
    && python3 -c "import ezdxf; print('ezdxf OK', ezdxf.__version__)" \
    && python3 -c "import fastapi; print('fastapi OK')"

# App code (nested -> flat in image: backend/*.py to /app, frontend/*.html to /app/frontend)
COPY backend/*.py ./
COPY frontend/index.html ./frontend/
COPY frontend/scan_view.html ./frontend/
COPY frontend/markup.html ./frontend/
COPY *.md ./

# 3D scan engine note: OpenSfM is NOT on PyPI and building it from source
# needs a C++ toolchain + Ceres (too heavy for this container); the Dust3r
# alternative needs PyTorch + ~2GB weights + GBs of RAM. Neither is installed
# here — backend/scan.py runs without an engine and fails scan jobs
# gracefully (credits refunded). To enable real reconstruction, deploy a
# larger container/GPU worker with torch+dust3r+weights and set
# DUST3R_CHECKPOINT. See SCAN-FEATURE.md.

# ODA File Converter - see setup-oda.sh
# 1. Download .deb from https://www.opendesign.com/guestfiles/oda_file_converter
# 2. Save as oda-converter.deb in project root
# 3. Uncomment the lines below:
# COPY oda-converter.deb /tmp/oda.deb
# RUN dpkg -i /tmp/oda.deb || apt-get install -f -y && rm /tmp/oda.deb
# ENV PATH="/usr/bin:$PATH"

# Create dirs
RUN mkdir -p uploads outputs frontend && chmod 777 uploads outputs

# Env defaults
ENV APP_URL=""
ENV STRIPE_SECRET_KEY=""
ENV STRIPE_WEBHOOK_SECRET=""

EXPOSE 8099

# Run with gunicorn (flat: main:app, not backend.main:app)
CMD ["gunicorn", "main:app", \
     "--workers", "2", \
     "--worker-class", "uvicorn.workers.UvicornWorker", \
     "--bind", "0.0.0.0:8099", \
     "--timeout", "300"]

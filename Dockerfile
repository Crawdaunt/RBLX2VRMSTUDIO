# Production Dockerfile for RBLX2VRM Studio (Headless Blender 4.2 LTS + FastAPI)
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PUBLIC_WEB_MODE=true \
    PORT=8765 \
    BLENDER_VERSION=4.2.3 \
    BLENDER_MAJOR=4.2 \
    BLENDER_EXE=/opt/blender/blender

# System libraries required by headless Blender & Pillow
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip python3-venv \
    curl xz-utils ca-certificates \
    libx11-6 libxi6 libxfixes3 libxrender1 libxkbcommon0 \
    libxxf86vm1 libgl1 libegl1 libgomp1 libsm6 libice6 \
    && rm -rf /var/lib/apt/lists/*

# Download official headless Blender 4.2 LTS x86_64
RUN mkdir -p /opt/blender && \
    curl -fsSL "https://download.blender.org/release/Blender${BLENDER_MAJOR}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
      -o /tmp/blender.tar.xz && \
    tar -xJf /tmp/blender.tar.xz -C /opt/blender --strip-components=1 && \
    rm -f /tmp/blender.tar.xz && \
    /opt/blender/blender --version

WORKDIR /srv/rblx2vrm

COPY requirements.txt ./
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

ENV PATH="/opt/venv/bin:${PATH}"

COPY app ./app
COPY static ./static
COPY obs_plugin ./obs_plugin

RUN useradd -m -u 10001 appuser && \
    mkdir -p /srv/rblx2vrm/jobs /srv/rblx2vrm/samples && \
    chown -R appuser:appuser /srv/rblx2vrm

USER appuser

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8765/api/health || exit 1

CMD ["sh", "-c", "uvicorn app.server:app --host 0.0.0.0 --port ${PORT:-8765} --workers 1"]

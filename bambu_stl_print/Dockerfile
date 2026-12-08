FROM ubuntu:24.04

# Ubuntu 24.04 because the OrcaSlicer AppImage is built against it (webkit2gtk-4.1).
ARG ORCA_VERSION=2.3.1
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates curl python3 xvfb xauth locales \
        libgtk-3-0t64 libwebkit2gtk-4.1-0 libgl1 libegl1 libglu1-mesa libosmesa6 \
        libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 libsecret-1-0 libfuse2t64 \
    && locale-gen en_US.UTF-8 \
    && curl -fL --retry 3 --connect-timeout 30 --max-time 1200 -o /tmp/orca.AppImage \
        "https://github.com/SoftFever/OrcaSlicer/releases/download/v${ORCA_VERSION}/OrcaSlicer_Linux_AppImage_Ubuntu2404_V${ORCA_VERSION}.AppImage" \
    && chmod +x /tmp/orca.AppImage && cd /tmp && ./orca.AppImage --appimage-extract >/dev/null \
    && mv /tmp/squashfs-root /opt/orca && rm /tmp/orca.AppImage \
    && rm -rf /var/lib/apt/lists/*

ENV LANG=en_US.UTF-8
COPY app.py /app.py
CMD ["python3", "-u", "/app.py"]

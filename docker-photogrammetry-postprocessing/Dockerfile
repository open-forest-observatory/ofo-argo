# Before upgrading this base image, see the notes in crop_raster_save_cog (postprocessing/postprocess.py)
FROM ghcr.io/osgeo/gdal:ubuntu-small-3.8.4

# Install system dependencies. ca-certificates is listed explicitly so it is upgraded past the
# base image's stale bundle, which lacks roots newer CA chains rely on (e.g. the Jetstream2 S3
# endpoint's cert chains to "SSL.com TLS RSA Root CA 2022" since its Nov 2026 renewal).
RUN apt-get update && apt-get install -y \
    ca-certificates \
    python3-pip \
    curl \
    unzip \
    wget \
    && rm -rf /var/lib/apt/lists/*

# Install rclone
RUN curl https://rclone.org/install.sh | bash

# Set working directory
WORKDIR /app

RUN pip3 install --upgrade pip

# Copy requirements first to avoid re-installing if the scripts are changed
COPY requirements.txt .
# Install Python packages
RUN pip3 install --no-cache-dir -r requirements.txt

# Copy files
COPY postprocessing/ postprocessing/
COPY entrypoint.py .
COPY pyproject.toml .

# Install the package so postprocess is importable from anywhere
RUN pip3 install --no-cache-dir -e .

# Print output immediately so it appears in container logs
ENV PYTHONUNBUFFERED=1

ENTRYPOINT ["python3", "/app/entrypoint.py"]

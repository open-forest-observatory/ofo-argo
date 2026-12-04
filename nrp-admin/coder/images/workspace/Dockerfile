# OFO Coder workspace image (ghcr.io/open-forest-observatory/coder-workspace).
# Ubuntu 26.04 + Xfce desktop via TigerVNC/noVNC, Python (uv) + JupyterLab, R with r2u binary packages,
# QGIS desktop, and Metashape Professional (GUI + Python module). Tool choices follow the Jetstream2
# dev VMs (github.com/open-forest-observatory/ofo-ansible), without conda, RStudio Server, iRODS or Sublime. Built by .github/workflows/publish-coder-workspace-image.yml.
FROM ubuntu:26.04

ARG DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=Etc/UTC

# --- Base tools, desktop, and Metashape runtime libraries -----------------------------------------
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl wget gnupg sudo git less nano vim htop tmux unzip zip rsync jq \
      rclone libimage-exiftool-perl \
      build-essential locales tzdata \
      xfce4 xfce4-terminal dbus-x11 x11-xserver-utils xfonts-base fonts-dejavu adwaita-icon-theme \
      tigervnc-standalone-server novnc websockify supervisor \
      libgl1 libglu1-mesa libglib2.0-0 libgomp1 libcurl4 libfontconfig1 libdbus-1-3 \
      libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
      libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 \
    && rm -rf /var/lib/apt/lists/*

# --- Workspace user: `coder`, UID/GID 1000 (the template runs pods as 1000), passwordless sudo -----
# Ubuntu's base image ships a UID-1000 `ubuntu` user; remove it so `coder` can take that UID.
RUN (userdel -r ubuntu 2>/dev/null || true) \
    && useradd --create-home --uid 1000 --user-group --shell /bin/bash coder \
    && echo "coder ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/coder \
    && chmod 0440 /etc/sudoers.d/coder

# --- R + r2u (CRAN as Ubuntu binaries, installed via bspm from install.packages()) ----------------
# Mirrors r2u's add_cranapt script for Ubuntu 26.04 ("resolute").
RUN curl -fsSL https://cloud.r-project.org/bin/linux/ubuntu/marutter_pubkey.asc \
      -o /etc/apt/trusted.gpg.d/cran_ubuntu_key.asc \
    && echo "deb [arch=amd64] https://cloud.r-project.org/bin/linux/ubuntu resolute-cran40/" \
      > /etc/apt/sources.list.d/cran_r.list \
    && curl -fsSL https://eddelbuettel.github.io/r2u/assets/dirk_eddelbuettel_key.asc \
      -o /etc/apt/trusted.gpg.d/cranapt_key.asc \
    && echo "deb [arch=amd64] https://r2u.stat.illinois.edu/ubuntu resolute main" \
      > /etc/apt/sources.list.d/cranapt.list \
    && printf 'Package: *\nPin: release o=CRAN-Apt Project\nPin: release l=CRAN-Apt Packages\nPin-Priority: 700\n' \
      > /etc/apt/preferences.d/99cranapt \
    && apt-get update && apt-get install -y --no-install-recommends \
      r-base-core r-base-dev python3-dbus python3-gi python3-apt r-cran-bspm \
    && rm -rf /var/lib/apt/lists/* \
    && printf '%s\n' \
      'options(repos = c(CRAN = "https://cloud.r-project.org"))' \
      'options(bspm.sudo = TRUE, bspm.version.check = FALSE)' \
      'suppressMessages(bspm::enable())' >> /etc/R/Rprofile.site

# Preinstalled R packages (r2u binaries): the list from ofo-ansible roles/ofo/tasks/r.yaml,
# minus maptools (archived on CRAN). Edit r-packages.txt to change.
COPY r-packages.txt /tmp/r-packages.txt
RUN apt-get update \
    && grep -v '^\s*#' /tmp/r-packages.txt | xargs apt-get install -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /tmp/r-packages.txt

# --- QGIS desktop (official qgis.org repo, latest release for this Ubuntu) -----------------------
RUN mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://download.qgis.org/downloads/qgis-archive-keyring.gpg \
      -o /etc/apt/keyrings/qgis-archive-keyring.gpg \
    && printf '%s\n' 'Types: deb' 'URIs: https://qgis.org/ubuntu' 'Suites: resolute' \
      'Architectures: amd64' 'Components: main' 'Signed-By: /etc/apt/keyrings/qgis-archive-keyring.gpg' \
      > /etc/apt/sources.list.d/qgis.sources \
    && apt-get update && apt-get install -y --no-install-recommends qgis qgis-plugin-grass \
    && rm -rf /var/lib/apt/lists/*

# --- Python (uv-managed, pinned version) + JupyterLab and common packages ------------------------
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/
ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH
COPY requirements.txt /tmp/requirements.txt
RUN uv venv /opt/venv --python 3.12 \
    && uv pip install --no-cache -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# --- Metashape Professional 2.2.x (same minor as the automate-metashape workflow image) ----------
# License: AGISOFT_FLS (host:port of the floating license server) is set at runtime from the
# `agisoft-license` secret. The Python module reads it directly; for the GUI, the template's startup
# script writes /opt/metashape-pro/server.lic from it (as ofo-ansible does), hence coder owns the dir.
ARG METASHAPE_VERSION=2.2.3
RUN V=$(echo "$METASHAPE_VERSION" | tr . _) \
    && curl -fsSL "https://download.agisoft.com/metashape-pro_${V}_amd64.tar.gz" | tar -xz -C /opt \
    && ln -s /opt/metashape-pro/metashape.sh /usr/local/bin/metashape \
    && uv pip install --no-cache \
      "https://download.agisoft.com/Metashape-${METASHAPE_VERSION}-cp37.cp38.cp39.cp310.cp311-abi3-linux_x86_64.whl" \
    && printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=Agisoft Metashape Pro' \
      'Exec=/opt/metashape-pro/metashape.sh' 'Icon=/opt/metashape-pro/metashape.png' 'Categories=Graphics;' \
      > /usr/share/applications/metashape.desktop

# Let users add Python packages to the shared env for a session (lost on restart; use a venv in
# $HOME for anything that must persist).
RUN chown -R coder:coder /opt/venv /opt/metashape-pro

# --- Desktop: supervisord runs Xtigervnc (:1, localhost only) + Xfce + noVNC on :6081 -------------
COPY supervisord.conf /etc/coder-desktop/supervisord.conf
COPY novnc-index.html /usr/share/novnc/index.html

USER coder
WORKDIR /home/coder

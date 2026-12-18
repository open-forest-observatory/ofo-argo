#!/usr/bin/env bash
# Installs the OFO workspace toolset into an Ubuntu 26.04 image. Used by Dockerfile.selkies; kept separate
# so another image (e.g. a different desktop) can reuse it. Run as real root.
#
# Tool choices follow the Jetstream2 dev VMs (github.com/open-forest-observatory/ofo-ansible), without
# conda, RStudio Server, iRODS or Sublime: R with r2u binaries (+ r-packages.txt), QGIS desktop,
# Python via uv (+ requirements.txt, incl. JupyterLab; conda-style `act`/`mkenv` helpers in ofo-envs.sh), Metashape Pro (GUI + Python module),
# rclone, exiftool.
#
# Usage: install-tools.sh <step>, one Dockerfile RUN per step, in this order:
#   base, r, qgis, metashape, r-packages, python
# Separate steps give separate image layers. Layers download and unpack in parallel (one big layer
# unpacks on a single core, which dominated pull time), and a change to a later step (e.g.
# requirements.txt) leaves earlier layers cached on nodes. Steps are ordered least- to most-often
# changed. Each step cleans the apt lists it fetched so they don't end up in its layer.
#
# Expects env (build-time only): METASHAPE_VERSION; UV_PYTHON_INSTALL_DIR (where uv puts the image's
# Python); VIRTUAL_ENV (the image env to create, e.g. /opt/envs/ofo). uv on PATH.
# Optional env: WORKSPACE_UID (default 1000), the workspace user that owns the image env and Metashape.
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
HERE="$(cd "$(dirname "$0")" && pwd)"
CODENAME=resolute # Ubuntu 26.04
: "${METASHAPE_VERSION:?}" "${VIRTUAL_ENV:?}"
WORKSPACE_UID="${WORKSPACE_UID:-1000}"

apt_install() {
  apt-get update
  apt-get install -y --no-install-recommends "$@"
  apt-get clean
  rm -rf /var/lib/apt/lists/*
}

case "${1:?step: base|r|r-packages|qgis|metashape|python}" in

# --- Base tools, Metashape runtime libraries, glycin workaround -----------------------------------
base)
  apt_install \
    ca-certificates curl wget gnupg sudo git less nano vim htop tmux unzip zip rsync jq \
    rclone libimage-exiftool-perl build-essential locales tzdata \
    libgl1 libglu1-mesa libglib2.0-0 libgomp1 libcurl4 libfontconfig1 libdbus-1-3 \
    libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
    libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1
  # Work around GTK image loading failing on NRP nodes that report MemAvailable: 0 (see the .c file).
  gcc -O2 -shared -fPIC -o /usr/local/lib/glycin-rlimit-shim.so "$HERE/glycin-rlimit-shim.c" -ldl
  echo /usr/local/lib/glycin-rlimit-shim.so >> /etc/ld.so.preload
  ;;

# --- R + r2u (CRAN as Ubuntu binaries; install.packages() goes through bspm) ----------------------
# Mirrors r2u's add_cranapt script.
r)
  curl -fsSL https://cloud.r-project.org/bin/linux/ubuntu/marutter_pubkey.asc \
    -o /etc/apt/trusted.gpg.d/cran_ubuntu_key.asc
  echo "deb [arch=amd64] https://cloud.r-project.org/bin/linux/ubuntu ${CODENAME}-cran40/" \
    > /etc/apt/sources.list.d/cran_r.list
  curl -fsSL https://eddelbuettel.github.io/r2u/assets/dirk_eddelbuettel_key.asc \
    -o /etc/apt/trusted.gpg.d/cranapt_key.asc
  echo "deb [arch=amd64] https://r2u.stat.illinois.edu/ubuntu ${CODENAME} main" \
    > /etc/apt/sources.list.d/cranapt.list
  printf 'Package: *\nPin: release o=CRAN-Apt Project\nPin: release l=CRAN-Apt Packages\nPin-Priority: 700\n' \
    > /etc/apt/preferences.d/99cranapt
  apt_install r-base-core r-base-dev python3-dbus python3-gi python3-apt r-cran-bspm
  cat >> /etc/R/Rprofile.site <<'EOF'
options(repos = c(CRAN = "https://cloud.r-project.org"))
options(bspm.sudo = TRUE, bspm.version.check = FALSE)
suppressMessages(bspm::enable())
EOF
  ;;

# Preinstalled R packages (r2u binaries).
r-packages)
  # shellcheck disable=SC2046
  apt_install $(grep -v '^\s*#' "$HERE/r-packages.txt")
  ;;

# --- QGIS desktop (official qgis.org repo, latest release for this Ubuntu) -----------------------
qgis)
  mkdir -p /etc/apt/keyrings
  curl -fsSL https://download.qgis.org/downloads/qgis-archive-keyring.gpg \
    -o /etc/apt/keyrings/qgis-archive-keyring.gpg
  printf '%s\n' 'Types: deb' 'URIs: https://qgis.org/ubuntu' "Suites: ${CODENAME}" \
    'Architectures: amd64' 'Components: main' 'Signed-By: /etc/apt/keyrings/qgis-archive-keyring.gpg' \
    > /etc/apt/sources.list.d/qgis.sources
  apt_install qgis qgis-plugin-grass
  ;;

# --- Metashape Professional GUI (same 2.2 minor as the automate-metashape workflow image) --------
# License: AGISOFT_FLS (host:port) is set at runtime from the `agisoft-license` secret. The Python
# module reads it directly; the template's startup script writes the GUI's server.lic from it.
metashape)
  V=$(echo "$METASHAPE_VERSION" | tr . _)
  curl -fsSL "https://download.agisoft.com/metashape-pro_${V}_amd64.tar.gz" | tar -xz -C /opt
  ln -sf /opt/metashape-pro/metashape.sh /usr/local/bin/metashape
  printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=Agisoft Metashape Pro' \
    'Exec=/opt/metashape-pro/metashape.sh' 'Icon=/opt/metashape-pro/metashape.png' 'Categories=Graphics;' \
    > /usr/share/applications/metashape.desktop
  # The workspace user owns it: the startup script writes server.lic there. (Chown in the same step,
  # or the next layer would carry a second copy of every file.)
  chown -R "${WORKSPACE_UID}:${WORKSPACE_UID}" /opt/metashape-pro
  ;;

# --- Python (uv-managed, pinned version) + JupyterLab, common packages, Metashape module ---------
python)
  # The image env, $VIRTUAL_ENV (/opt/envs/ofo): never auto-activated; `act ofo` activates it in a
  # shell, and JupyterLab runs from it. --seed adds pip, so Jupyter's `%pip install` works.
  mkdir -p "$(dirname "$VIRTUAL_ENV")"
  uv venv "$VIRTUAL_ENV" --python 3.12 --seed
  uv pip install --no-cache -r "$HERE/requirements.txt"
  uv pip install --no-cache \
    "https://download.agisoft.com/Metashape-${METASHAPE_VERSION}-cp37.cp38.cp39.cp310.cp311-abi3-linux_x86_64.whl"
  # The workspace user owns the env (package adds last only until restart; make your own env with
  # `mkenv` to persist).
  chown -R "${WORKSPACE_UID}:${WORKSPACE_UID}" "$VIRTUAL_ENV"
  # act / deact / mkenv for interactive bash (login shells via profile.d, others via bash.bashrc).
  install -m 644 "$HERE/ofo-envs.sh" /etc/profile.d/ofo-envs.sh
  echo '[ -f /etc/profile.d/ofo-envs.sh ] && . /etc/profile.d/ofo-envs.sh' >> /etc/bash.bashrc
  ;;

*)
  echo "unknown step: $1" >&2
  exit 1
  ;;
esac

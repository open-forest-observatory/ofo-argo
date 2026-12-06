# OFO Python environments: conda-style named envs on top of uv. Installed as /etc/profile.d/ofo-envs.sh
# and sourced from /etc/bash.bashrc, so it's defined in every interactive bash. Nothing is activated
# automatically; the shell stays stock until you run `act`.
#
#   act                           list envs (yours, then the image's) and the active one
#   act <name>                    activate ~/envs/<name>, or else /opt/envs/<name>
#   deact                         deactivate the active env
#   mkenv <name> [py-version]     create ~/envs/<name> (default Python 3.12); then `act <name>`
#
# Your envs (~/envs) are on the home disk and persist; their Pythons are downloaded by uv into
# ~/.local/share/uv/python, also on the home disk. Image envs (/opt/envs) come with the image: changes
# to them last only until the workspace restarts. A name in ~/envs wins over the same name in /opt/envs.

[ -n "${BASH_VERSION:-}" ] || return 0
case $- in *i*) ;; *) return 0 ;; esac

OFO_USER_ENVS="$HOME/envs"
OFO_IMAGE_ENVS=/opt/envs

_ofo_envs_in() {
  local d
  for d in "$1"/*/; do
    [ -f "${d}bin/activate" ] && basename "$d"
  done
}

act() {
  if [ $# -eq 0 ]; then
    echo "Your envs ($OFO_USER_ENVS):"
    _ofo_envs_in "$OFO_USER_ENVS" | sed 's/^/  /'
    echo "Image envs ($OFO_IMAGE_ENVS):"
    _ofo_envs_in "$OFO_IMAGE_ENVS" | sed 's/^/  /'
    [ -n "${VIRTUAL_ENV:-}" ] && echo "Active: $VIRTUAL_ENV"
    return 0
  fi
  local dir
  for dir in "$OFO_USER_ENVS/$1" "$OFO_IMAGE_ENVS/$1"; do
    if [ -f "$dir/bin/activate" ]; then
      if [ -n "${VIRTUAL_ENV:-}" ] && declare -F deactivate >/dev/null; then deactivate; fi
      . "$dir/bin/activate"
      return 0
    fi
  done
  echo "act: no env named '$1'. Run 'act' to list envs, or 'mkenv $1' to create it." >&2
  return 1
}

deact() {
  if declare -F deactivate >/dev/null; then
    deactivate
  else
    echo "deact: no env is active" >&2
    return 1
  fi
}

mkenv() {
  if [ $# -lt 1 ] || [ $# -gt 2 ]; then
    echo "usage: mkenv <name> [python-version]   (default 3.12)" >&2
    return 2
  fi
  case $1 in
    "" | .* | */*) echo "mkenv: invalid name '$1'" >&2; return 2 ;;
  esac
  if [ -e "$OFO_USER_ENVS/$1" ]; then
    echo "mkenv: $OFO_USER_ENVS/$1 already exists" >&2
    return 1
  fi
  [ -d "$OFO_IMAGE_ENVS/$1" ] && echo "mkenv: note: this will shadow the image env '$1' for 'act $1'" >&2
  mkdir -p "$OFO_USER_ENVS"
  # --managed-python: always a uv-downloaded Python (kept on the home disk), never Ubuntu's, so the
  # env doesn't change or break when the image is rebuilt. --seed: include pip, so `pip install` and
  # Jupyter's `%pip` work (`uv pip install` is faster).
  uv venv "$OFO_USER_ENVS/$1" --python "${2:-3.12}" --managed-python --seed &&
    echo "Created $OFO_USER_ENVS/$1. Activate with: act $1"
}

_ofo_act_complete() {
  local names
  names="$(_ofo_envs_in "$OFO_USER_ENVS"; _ofo_envs_in "$OFO_IMAGE_ENVS")"
  mapfile -t COMPREPLY < <(compgen -W "$names" -- "${COMP_WORDS[COMP_CWORD]}")
}
complete -F _ofo_act_complete act

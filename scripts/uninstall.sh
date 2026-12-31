#!/bin/sh
# One-line uninstall for a Pesto host, the pesto CLI, or both.
# Works when the commands are not on PATH. Safe to pipe from curl.
set -eu

DELETE_MEMORIES=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --delete-memories) DELETE_MEMORIES=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --yes) ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

HOME_DIR="${HOME:?}"
REPO="${PESTO_REPO:-junobustos/pesto}"

host_present() {
  [ -f "$HOME_DIR/.local/share/pesto/host/src/docker-compose.yml" ] && return 0
  [ -x "$HOME_DIR/.local/bin/pesto-host" ] && return 0
  [ -x /usr/local/bin/pesto-host ] && return 0
  return 1
}

find_host_helper() {
  if [ -f "./scripts/uninstall-host.sh" ]; then
    printf '%s\n' "./scripts/uninstall-host.sh"
    return 0
  fi
  if [ -f "$HOME_DIR/.local/share/pesto/host/src/scripts/uninstall-host.sh" ]; then
    printf '%s\n' "$HOME_DIR/.local/share/pesto/host/src/scripts/uninstall-host.sh"
    return 0
  fi
  dest="${TMPDIR:-/tmp}/pesto-uninstall-host.sh"
  if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
    url="https://github.com/${REPO}/releases/download/${PESTO_RELEASE_TAG}/uninstall-host.sh"
  else
    url="https://github.com/${REPO}/releases/latest/download/uninstall-host.sh"
  fi
  if [ "$DRY_RUN" -eq 1 ] && [ ! -f "$dest" ]; then
    # Dry-run still needs a helper when this script is piped from curl.
    :
  fi
  if command -v curl >/dev/null 2>&1 && curl -fsSL -o "$dest" "$url"; then
    printf '%s\n' "$dest"
    return 0
  fi
  return 1
}

cli_is_pesto() {
  file="$1"
  [ -x "$file" ] || return 1
  help="$("$file" --help 2>/dev/null || true)"
  version="$("$file" version 2>/dev/null || true)"
  case "$help" in
    *"Pesto client"*) return 0 ;;
  esac
  case "$version" in
    pesto\ [0-9]*) return 0 ;;
  esac
  return 1
}

find_cli() {
  for candidate in "$HOME_DIR/.local/bin/pesto" /usr/local/bin/pesto; do
    if cli_is_pesto "$candidate"; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

run_client() {
  cli=""
  if cli="$(find_cli)"; then
    if [ "$DRY_RUN" -eq 1 ]; then
      "$cli" uninstall --dry-run
    else
      "$cli" uninstall
    fi
    return 0
  fi
  if [ -f "$HOME_DIR/.config/pesto/client.json" ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "dry-run: would remove $HOME_DIR/.config/pesto/client.json"
    else
      rm -f "$HOME_DIR/.config/pesto/client.json"
    fi
  fi
}

run_client

if host_present; then
  helper="$(find_host_helper)" || {
    echo "Could not find the host uninstall helper." >&2
    exit 1
  }
  set --
  if [ "$DRY_RUN" -eq 1 ]; then
    set -- "$@" --dry-run
  fi
  if [ "$DELETE_MEMORIES" -eq 1 ]; then
    set -- "$@" --delete-memories
  fi
  /bin/sh "$helper" "$@"
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: uninstall plan complete"
else
  echo "Pesto uninstall finished."
fi

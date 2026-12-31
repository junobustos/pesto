#!/bin/sh
# Short commands for an installed Pesto host (project pesto-host).
# Linux and macOS. On Windows, use pesto-host.ps1 or run this script in WSL.
set -eu

ROOT="${PESTO_HOST_DIR:-$HOME/.local/share/pesto/host}"
FILE="${PESTO_COMPOSE_FILE:-$ROOT/src/docker-compose.yml}"
KEYFILE="${PESTO_HOST_KEY:-$HOME/.config/pesto/host-api-key}"

# On a Mac the commands may live in ~/.local/bin or /usr/local/bin.
if [ "$(uname -s)" = "Darwin" ]; then
  for dir in "$HOME/.local/bin" /usr/local/bin; do
    if [ -x "$dir/pesto" ] || [ -x "$dir/pesto-host" ]; then
      case ":${PATH}:" in
        *":$dir:"*) ;;
        *) PATH="$dir:${PATH}" ;;
      esac
    fi
  done
  export PATH
fi

cmd="${1:-help}"
shift || true

if [ "$cmd" = "uninstall" ]; then
  script_dir="$(dirname "$0")"
  helper=""
  if [ -f "$ROOT/src/scripts/uninstall-host.sh" ]; then
    helper="$ROOT/src/scripts/uninstall-host.sh"
  elif [ -f "$script_dir/uninstall-host.sh" ]; then
    helper="$script_dir/uninstall-host.sh"
  elif [ -f "./scripts/uninstall-host.sh" ]; then
    helper="./scripts/uninstall-host.sh"
  fi
  if [ -z "$helper" ]; then
    echo "Could not find the uninstall helper." >&2
    exit 1
  fi
  exec /bin/sh "$helper" "$@"
fi

if [ ! -f "$FILE" ]; then
  echo "No installed host at $FILE. Run the host installer first." >&2
  exit 1
fi

compose() {
  docker compose -p pesto-host -f "$FILE" "$@"
}

case "$cmd" in
  status)
    compose ps
    ;;
  logs)
    compose logs --tail 100 "$@"
    ;;
  doctor)
    compose exec -T server python scripts/doctor.py
    ;;
  start)
    compose start
    ;;
  stop)
    compose stop
    ;;
  backup)
    mkdir -p "$HOME/backups"
    chmod 700 "$HOME/backups"
    out="$HOME/backups/pesto-$(date +%Y%m%d-%H%M%S).dump"
    compose stop server
    dump_ok=0
    cleanup() {
      if [ "$dump_ok" -ne 1 ]; then
        rm -f "$out"
      fi
      compose start server >/dev/null 2>&1 || true
    }
    trap cleanup EXIT
    (umask 077; compose exec -T postgres pg_dump -U pesto -d pesto -Fc > "$out")
    dump_ok=1
    trap - EXIT
    compose start server
    chmod 600 "$out"
    echo "Wrote $out"
    ;;
  rotate-key)
    created="$(compose exec -T server python scripts/create_api_key.py local host --replace-label)"
    key="$(printf '%s\n' "$created" | sed -n 's/^API Key: //p' | head -n 1)"
    case "$key" in
      lk_*) ;;
      *) echo "Could not rotate the host key." >&2; exit 1 ;;
    esac
    mkdir -p "$HOME/.config/pesto"
    chmod 700 "$HOME/.config/pesto"
    (umask 077; printf '%s\n' "$key" > "$KEYFILE")
    chmod 600 "$KEYFILE"
    echo "API key: $key"
    echo "Saved to $KEYFILE. Clients still using the previous key must be updated."
    ;;
  upgrade)
    echo "Download the new install-host.sh from https://github.com/junobustos/pesto/releases and run it again."
    echo "A rerun keeps a working key and rebuilds project pesto-host."
    ;;
  help|*)
    echo "Usage: pesto-host status|logs|doctor|start|stop|backup|rotate-key|upgrade|uninstall [--delete-memories]"
    ;;
esac

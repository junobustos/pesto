#!/bin/sh
# Remove a Pesto host installed by v0.1.1, v0.1.2, or this tree.
# Keeps memories unless --delete-memories is passed. Touches only Pesto's
# compose project, images, files, and a runtime that Pesto installed.
set -eu

DELETE_MEMORIES=0
DRY_RUN=0
FROM_APP=0
KEEP_APP=0
for arg in "$@"; do
  case "$arg" in
    --delete-memories) DELETE_MEMORIES=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --from-app) FROM_APP=1; KEEP_APP=1 ;;
    --keep-app) KEEP_APP=1 ;;
    --yes) ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

PROJECT="pesto-host"
IMAGE_REPO="ghcr.io/junobustos/pesto-host"
HOME_DIR="${HOME:?}"
SHARE="$HOME_DIR/.local/share/pesto"
HOST_ROOT="${PESTO_HOST_DIR:-$SHARE/host}"
COMPOSE_FILE="${PESTO_COMPOSE_FILE:-$HOST_ROOT/src/docker-compose.yml}"
RUNTIME_DIR="${PESTO_RUNTIME_DIR:-$SHARE/runtime}"
CONFIG_DIR="$HOME_DIR/.config/pesto"
USER_BIN="$HOME_DIR/.local/bin"
SYSTEM_BIN="${PESTO_SYSTEM_BIN:-/usr/local/bin}"
MARKER_SHARE="$SHARE/runtime-owner"
MARKER_CONFIG="$CONFIG_DIR/runtime-owner"

log() {
  printf '%s\n' "$1"
  if [ -n "${PESTO_SETUP_LOG:-}" ]; then
    printf '%s\n' "$1" >> "$PESTO_SETUP_LOG"
  fi
}

plain() {
  if [ "$FROM_APP" -eq 1 ]; then
    log "$1"
  else
    log "$2"
  fi
}

os_name() {
  uname -s
}

prepend_runtime_path() {
  if [ -d "$RUNTIME_DIR/bin" ]; then
    PATH="$RUNTIME_DIR/bin:$PATH"
    export PATH
  fi
  if [ -d "$USER_BIN" ]; then
    PATH="$USER_BIN:$PATH"
    export PATH
  fi
  if [ -S "$HOME_DIR/.colima/default/docker.sock" ]; then
    DOCKER_HOST="unix://$HOME_DIR/.colima/default/docker.sock"
    export DOCKER_HOST
  fi
}

docker_ready() {
  command -v docker >/dev/null 2>&1 || return 1
  docker info >/dev/null 2>&1 || return 1
  return 0
}

safe_token() {
  value="$1"
  case "$value" in
    ""|-*|*[!A-Za-z0-9_.:/-]*) return 1 ;;
  esac
  [ "${#value}" -lt 200 ]
}

volume_allowed() {
  safe_token "$1" || return 1
  case "$1" in
    pesto-host_*) return 0 ;;
    *) return 1 ;;
  esac
}

image_allowed() {
  case "$1" in
    "$IMAGE_REPO"|"$IMAGE_REPO":*|"$IMAGE_REPO"@*) return 0 ;;
    *) return 1 ;;
  esac
}

read_marker() {
  if [ -f "$MARKER_CONFIG" ]; then
    tr -d '\r\n' < "$MARKER_CONFIG"
    return 0
  fi
  if [ -f "$MARKER_SHARE" ]; then
    tr -d '\r\n' < "$MARKER_SHARE"
    return 0
  fi
  printf ''
}

colima_from_pesto_runtime() {
  [ -x "$RUNTIME_DIR/bin/colima" ]
}

colima_on_path_is_pesto() {
  command -v colima >/dev/null 2>&1 || return 1
  resolved="$(command -v colima)"
  case "$resolved" in
    "$RUNTIME_DIR/bin/colima") return 0 ;;
  esac
  return 1
}

runtime_owned() {
  marker="$(read_marker)"
  case "$marker" in
    pesto|colima|owned) return 0 ;;
  esac
  if colima_from_pesto_runtime; then
    return 0
  fi
  if colima_on_path_is_pesto; then
    return 0
  fi
  return 1
}

pesto_host_is_pesto() {
  file="$1"
  [ -f "$file" ] || return 1
  grep -q "installed Pesto host" "$file" 2>/dev/null || return 1
  grep -q "pesto-host" "$file" 2>/dev/null || return 1
  return 0
}

pesto_cli_is_pesto() {
  file="$1"
  [ -f "$file" ] || return 1
  if grep -q "Pesto client" "$file" 2>/dev/null; then
    return 0
  fi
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

remove_file_if_pesto() {
  path="$1"
  kind="$2"
  [ -e "$path" ] || return 0
  if [ "$kind" = "host" ]; then
    pesto_host_is_pesto "$path" || return 0
  else
    pesto_cli_is_pesto "$path" || return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log "dry-run: would remove $path"
    return 0
  fi
  if [ -w "$path" ] || [ -w "$(dirname "$path")" ]; then
    rm -f "$path"
    return 0
  fi
  if command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
    sudo -n rm -f "$path"
  fi
}

run_docker() {
  if [ "$DRY_RUN" -eq 1 ]; then
    log "dry-run: docker $*"
    return 0
  fi
  docker "$@"
}

compose_down() {
  if ! docker_ready; then
    log "The host helper is not running, so leftover files will still be removed."
    return 0
  fi
  if [ -f "$COMPOSE_FILE" ]; then
    if [ "$DELETE_MEMORIES" -eq 1 ]; then
      if [ "$DRY_RUN" -eq 1 ]; then
        log "dry-run: docker compose -p $PROJECT -f $COMPOSE_FILE down -v"
        remove_project_volumes
      else
        docker compose -p "$PROJECT" -f "$COMPOSE_FILE" down -v || true
      fi
    else
      if [ "$DRY_RUN" -eq 1 ]; then
        log "dry-run: docker compose -p $PROJECT -f $COMPOSE_FILE down"
        log "dry-run: keep memories in project $PROJECT volumes"
      else
        docker compose -p "$PROJECT" -f "$COMPOSE_FILE" down || true
      fi
    fi
    return 0
  fi
  ids="$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" || true)"
  for id in $ids; do
    case "$id" in
      *[!A-Fa-f0-9]*) continue ;;
    esac
    run_docker rm -f "$id" || true
  done
  if [ "$DELETE_MEMORIES" -eq 1 ]; then
    remove_project_volumes
  else
    log "dry-run: keep memories in project $PROJECT volumes"
  fi
}

remove_project_volumes() {
  docker_ready || return 0
  names="$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT" || true)"
  extra="$(docker volume ls -q || true)"
  for name in $names $extra; do
    volume_allowed "$name" || continue
    if [ "$DRY_RUN" -eq 1 ]; then
      log "dry-run: would remove volume $name"
    else
      docker volume rm "$name" >/dev/null 2>&1 || true
    fi
  done
}

remove_images() {
  docker_ready || return 0
  images="$(docker images --format '{{.Repository}}:{{.Tag}}' || true)"
  host_ids=""
  for image in $images; do
    image_allowed "$image" || continue
    if [ "$DRY_RUN" -eq 1 ]; then
      log "dry-run: would remove image $image"
    else
      id="$(docker images -q "$image" || true)"
      host_ids="$host_ids $id"
      docker rmi "$image" >/dev/null 2>&1 || true
    fi
  done
  # pesto:local is the installer's tag of the same host image. Remove it only
  # when it is that image, never a developer checkout with a different id.
  if docker_ready && docker images -q pesto:local >/dev/null 2>&1; then
    local_id="$(docker images -q pesto:local | head -n 1)"
    for id in $host_ids; do
      if [ -n "$local_id" ] && [ "$local_id" = "$id" ]; then
        if [ "$DRY_RUN" -eq 1 ]; then
          log "dry-run: would remove image pesto:local"
        else
          docker rmi pesto:local >/dev/null 2>&1 || true
        fi
      fi
    done
  fi
}

remove_cli() {
  for dir in "$USER_BIN" "$SYSTEM_BIN"; do
    remove_file_if_pesto "$dir/pesto-host" host
    remove_file_if_pesto "$dir/pesto" cli
  done
}

remove_tree() {
  path="$1"
  [ -e "$path" ] || return 0
  if [ "$DRY_RUN" -eq 1 ]; then
    log "dry-run: would remove $path"
    return 0
  fi
  rm -rf "$path"
}

remove_app_config() {
  case "$(os_name)" in
    Darwin)
      remove_tree "$HOME_DIR/Library/Application Support/app.pesto.desktop"
      ;;
    Linux)
      remove_tree "$HOME_DIR/.config/app.pesto.desktop"
      ;;
  esac
}

remove_owned_runtime() {
  owned=0
  if runtime_owned; then
    owned=1
  fi
  if [ "$owned" -eq 0 ]; then
    log "dry-run: leaving a runtime that Pesto did not install"
    return 0
  fi
  if [ "$DELETE_MEMORIES" -eq 0 ]; then
    log "dry-run: keep memories, so the runtime that stores them stays"
    return 0
  fi
  if [ -x "$RUNTIME_DIR/bin/colima" ] || colima_on_path_is_pesto; then
    if [ "$DRY_RUN" -eq 1 ]; then
      log "dry-run: would stop the Pesto runtime and colima delete"
    else
      if [ -x "$RUNTIME_DIR/bin/colima" ]; then
        "$RUNTIME_DIR/bin/colima" stop >/dev/null 2>&1 || true
        "$RUNTIME_DIR/bin/colima" delete --force >/dev/null 2>&1 || true
      elif command -v colima >/dev/null 2>&1; then
        colima stop >/dev/null 2>&1 || true
        colima delete --force >/dev/null 2>&1 || true
      fi
    fi
  fi
  remove_tree "$RUNTIME_DIR"
}

trash_macos_app() {
  [ "$KEEP_APP" -eq 1 ] && return 0
  [ "$(os_name)" = "Darwin" ] || return 0
  for app in "$HOME_DIR/Applications/Pesto.app" "/Applications/Pesto.app"; do
    [ -d "$app" ] || continue
    ident=""
    if [ -f "$app/Contents/Info.plist" ]; then
      ident="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null || true)"
    fi
    [ "$ident" = "app.pesto.desktop" ] || continue
    if [ "$DRY_RUN" -eq 1 ]; then
      log "dry-run: would move $app to the Trash"
      continue
    fi
    mkdir -p "$HOME_DIR/.Trash"
    mv "$app" "$HOME_DIR/.Trash/Pesto.app" 2>/dev/null || true
  done
}

print_plan_header() {
  log "dry-run: project=$PROJECT"
  log "dry-run: compose=$COMPOSE_FILE"
  log "dry-run: share=$SHARE"
  log "dry-run: config=$CONFIG_DIR"
  log "dry-run: app-config-macos=$HOME_DIR/Library/Application Support/app.pesto.desktop"
  if [ "$DELETE_MEMORIES" -eq 1 ]; then
    log "dry-run: delete memories"
  else
    log "dry-run: keep memories"
  fi
  if runtime_owned; then
    log "dry-run: runtime=pesto-owned"
  else
    log "dry-run: runtime=not-owned"
  fi
}

prepend_runtime_path

if [ "$DRY_RUN" -eq 1 ]; then
  print_plan_header
fi

plain "pesto-uninstall: getting-ready" "pesto-uninstall: getting-ready"
plain "Getting things ready" "Getting things ready"

compose_down
if [ "$DELETE_MEMORIES" -eq 1 ]; then
  remove_project_volumes
fi
remove_images

plain "pesto-uninstall: removing" "Removing Pesto"
plain "Removing Pesto" "Removing Pesto"

remove_cli
remove_owned_runtime
remove_tree "$CONFIG_DIR"
if [ "$DELETE_MEMORIES" -eq 1 ] || ! runtime_owned; then
  remove_tree "$SHARE"
else
  remove_tree "$HOST_ROOT"
  remove_tree "$SHARE/setup.log"
  if [ -d "$SHARE" ]; then
    # Keep the runtime directory when memories stay in its volumes.
    :
  fi
fi
remove_app_config
trash_macos_app

if [ "$(os_name)" = "Linux" ] && [ "$FROM_APP" -eq 0 ]; then
  log "Move the Pesto app to the trash, or remove the Pesto package."
fi

plain "pesto-uninstall: done" "pesto-uninstall: done"
plain "Pesto is removed from this computer." "Pesto is removed from this computer."

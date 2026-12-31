#!/bin/sh
# Detect, install, and start the container runtime Pesto needs.
# macOS uses Colima, Lima, and the Docker CLI in the user's home folder.
# Linux uses Docker Engine from the official convenience script.
# Safe to rerun. --dry-run prints the plan and does not install anything.
set -eu

COLIMA_VERSION="0.10.3"
LIMA_VERSION="2.3.2"
DOCKER_CLI_VERSION="29.10.2"
COMPOSE_VERSION="5.8.1"
GET_DOCKER_SHA256="c9e2607b313b7a208027fa225b9d0454e72c9ff4cd0e2c5f7a9edd8eb6a890e4"

COLIMA_SHA_ARM64="980ad8bf61a4ca370243f4cb41401a61276dcd2c2502bee7b9b86f9250169f34"
COLIMA_SHA_X86_64="3082737fe8a98afda11cba7d9a20b6e56fe80c6153464beda04bec630758770b"
LIMA_SHA_ARM64="40fcf4757d218735382c25ac69b82eb6cff87e85f55eb476352372080d92cf51"
LIMA_SHA_X86_64="ee8fdd7001c04ae27056b212cef451a5453fa9533858a2d74773dc8a179f9f6f"
DOCKER_SHA_AARCH64="d014808f55a299eb8f61c8c13c47fc673bf8092a92ff87c48b33dc975fe895f6"
DOCKER_SHA_X86_64="9c6e016313cca6e838e902a8506e3da2aed0ebcbe0f1d40ca483e65e5523a14d"
COMPOSE_SHA_AARCH64="775ddf9cfad37b21a29dd83707481d3806c2a83ed2139bc5f19543857d341d81"
COMPOSE_SHA_X86_64="59ddcb7f6a077b2b11b361fca4c62a1de20fd44054ec6c98188c9bb993db4fbb"

DRY_RUN=0
NO_INSTALL=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --no-install-runtime) NO_INSTALL=1 ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done
if [ "${PESTO_RUNTIME_DRY_RUN:-}" = "1" ] || [ "${PESTO_HOST_DRY_RUN:-}" = "1" ]; then
  DRY_RUN=1
fi
if [ "${PESTO_NO_INSTALL_RUNTIME:-}" = "1" ]; then
  NO_INSTALL=1
fi

log() {
  printf '%s\n' "$1"
  if [ -n "${PESTO_SETUP_LOG:-}" ]; then
    printf '%s\n' "$1" >> "$PESTO_SETUP_LOG"
  fi
}

fail() {
  printf '%s\n' "$1" >&2
  if [ -n "${PESTO_SETUP_LOG:-}" ]; then
    printf '%s\n' "$1" >> "$PESTO_SETUP_LOG"
  fi
  exit 1
}

runtime_root() {
  printf '%s\n' "${PESTO_RUNTIME_DIR:-$HOME/.local/share/pesto/runtime}"
}

record_runtime_owner() {
  owner="$1"
  mkdir -p "$HOME/.local/share/pesto" "$HOME/.config/pesto"
  printf '%s\n' "$owner" > "$HOME/.local/share/pesto/runtime-owner"
  printf '%s\n' "$owner" > "$HOME/.config/pesto/runtime-owner"
}

prepend_runtime_path() {
  root="$(runtime_root)"
  if [ -d "$root/bin" ]; then
    PATH="$root/bin:$PATH"
    export PATH
  fi
  if [ -d "$HOME/.local/bin" ]; then
    PATH="$HOME/.local/bin:$PATH"
    export PATH
  fi
}

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

verify_sha256() {
  file="$1"
  expected="$2"
  actual="$(sha256_file "$file")"
  if [ "$actual" != "$expected" ]; then
    fail "The downloaded file did not match its checksum."
  fi
}

download() {
  url="$1"
  dest="$2"
  curl -fsSL --retry 3 --retry-delay 2 -o "$dest" "$url"
}

docker_ready() {
  command -v docker >/dev/null 2>&1 || return 1
  docker info >/dev/null 2>&1 || return 1
  docker compose version >/dev/null 2>&1 || return 1
  return 0
}

wait_for_docker() {
  i=0
  while [ "$i" -lt 90 ]; do
    if docker_ready; then
      return 0
    fi
    i=$((i + 1))
    sleep 2
  done
  return 1
}

elevate() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
    return
  fi
  if [ "${PESTO_RUNTIME_PKEXEC:-}" = "1" ] && command -v pkexec >/dev/null 2>&1; then
    pkexec "$@"
    return
  fi
  if command -v sudo >/dev/null 2>&1; then
    sudo "$@"
    return
  fi
  fail "Pesto needs permission to finish setup. Try again and allow the prompt."
}

linux_distro() {
  if [ -f /etc/os-release ]; then
    awk -F= '/^ID=/ { gsub(/"/, "", $2); print $2; exit }' /etc/os-release
  else
    printf '%s\n' unknown
  fi
}

macos_arch() {
  case "$(uname -m)" in
    arm64|aarch64) printf '%s\n' arm64 ;;
    x86_64) printf '%s\n' x86_64 ;;
    *) fail "This Mac CPU is not supported." ;;
  esac
}

print_macos_plan() {
  arch="$(macos_arch)"
  log "dry-run: runtime=colima"
  log "dry-run: arch=$arch"
  log "dry-run: colima=$COLIMA_VERSION"
  log "dry-run: lima=$LIMA_VERSION"
  log "dry-run: docker-cli=$DOCKER_CLI_VERSION"
  log "dry-run: compose=$COMPOSE_VERSION"
  log "dry-run: install-dir=$(runtime_root)"
  log "dry-run: colima-url=https://github.com/abiosoft/colima/releases/download/v${COLIMA_VERSION}/colima-Darwin-${arch}"
  log "dry-run: lima-url=https://github.com/lima-vm/lima/releases/download/v${LIMA_VERSION}/lima-${LIMA_VERSION}-Darwin-${arch}.tar.gz"
  if [ "$arch" = "arm64" ]; then
    log "dry-run: docker-cli-url=https://download.docker.com/mac/static/stable/aarch64/docker-${DOCKER_CLI_VERSION}.tgz"
    log "dry-run: compose-url=https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-darwin-aarch64"
    log "dry-run: colima-sha256=$COLIMA_SHA_ARM64"
    log "dry-run: lima-sha256=$LIMA_SHA_ARM64"
    log "dry-run: docker-cli-sha256=$DOCKER_SHA_AARCH64"
    log "dry-run: compose-sha256=$COMPOSE_SHA_AARCH64"
  else
    log "dry-run: docker-cli-url=https://download.docker.com/mac/static/stable/x86_64/docker-${DOCKER_CLI_VERSION}.tgz"
    log "dry-run: compose-url=https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-darwin-x86_64"
    log "dry-run: colima-sha256=$COLIMA_SHA_X86_64"
    log "dry-run: lima-sha256=$LIMA_SHA_X86_64"
    log "dry-run: docker-cli-sha256=$DOCKER_SHA_X86_64"
    log "dry-run: compose-sha256=$COMPOSE_SHA_X86_64"
  fi
}

print_linux_plan() {
  log "dry-run: runtime=docker-engine"
  log "dry-run: distro=$(linux_distro)"
  log "dry-run: installer-url=https://get.docker.com"
  log "dry-run: installer-sha256=$GET_DOCKER_SHA256"
}

install_macos_runtime() {
  arch="$(macos_arch)"
  root="$(runtime_root)"
  work="${TMPDIR:-/tmp}/pesto-runtime-$$"
  mkdir -p "$work" "$root/bin" "$HOME/.docker/cli-plugins"
  log "pesto-setup: getting-ready"

  if [ "$arch" = "arm64" ]; then
    colima_sha="$COLIMA_SHA_ARM64"
    lima_sha="$LIMA_SHA_ARM64"
    docker_sha="$DOCKER_SHA_AARCH64"
    compose_sha="$COMPOSE_SHA_AARCH64"
    docker_arch="aarch64"
    compose_arch="aarch64"
  else
    colima_sha="$COLIMA_SHA_X86_64"
    lima_sha="$LIMA_SHA_X86_64"
    docker_sha="$DOCKER_SHA_X86_64"
    compose_sha="$COMPOSE_SHA_X86_64"
    docker_arch="x86_64"
    compose_arch="x86_64"
  fi

  download "https://github.com/abiosoft/colima/releases/download/v${COLIMA_VERSION}/colima-Darwin-${arch}" \
    "$work/colima"
  verify_sha256 "$work/colima" "$colima_sha"
  install -m 0755 "$work/colima" "$root/bin/colima"

  download "https://github.com/lima-vm/lima/releases/download/v${LIMA_VERSION}/lima-${LIMA_VERSION}-Darwin-${arch}.tar.gz" \
    "$work/lima.tgz"
  verify_sha256 "$work/lima.tgz" "$lima_sha"
  tar -xzf "$work/lima.tgz" -C "$root"

  download "https://download.docker.com/mac/static/stable/${docker_arch}/docker-${DOCKER_CLI_VERSION}.tgz" \
    "$work/docker.tgz"
  verify_sha256 "$work/docker.tgz" "$docker_sha"
  tar -xzf "$work/docker.tgz" -C "$work"
  install -m 0755 "$work/docker/docker" "$root/bin/docker"

  download "https://github.com/docker/compose/releases/download/v${COMPOSE_VERSION}/docker-compose-darwin-${compose_arch}" \
    "$work/docker-compose"
  verify_sha256 "$work/docker-compose" "$compose_sha"
  install -m 0755 "$work/docker-compose" "$HOME/.docker/cli-plugins/docker-compose"
  install -m 0755 "$work/docker-compose" "$root/bin/docker-compose"

  rm -rf "$work"
  record_runtime_owner pesto
  prepend_runtime_path
}

start_macos_runtime() {
  prepend_runtime_path
  if docker_ready; then
    return 0
  fi
  if command -v colima >/dev/null 2>&1; then
    log "pesto-setup: getting-ready"
    colima start --runtime docker >/dev/null
    if [ -S "$HOME/.colima/default/docker.sock" ]; then
      DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
      export DOCKER_HOST
    fi
  elif [ -d /Applications/Docker.app ]; then
    open -a Docker >/dev/null 2>&1 || true
  elif [ -d /Applications/OrbStack.app ]; then
    open -a OrbStack >/dev/null 2>&1 || true
  fi
  wait_for_docker
}

install_linux_runtime() {
  distro="$(linux_distro)"
  case "$distro" in
    ubuntu|debian|fedora|rhel|centos) ;;
    *)
      log "This Linux distribution is not in the tested list. Setup will still try the official installer."
      ;;
  esac
  work="${TMPDIR:-/tmp}/pesto-runtime-$$"
  mkdir -p "$work"
  log "pesto-setup: getting-ready"
  download "https://get.docker.com" "$work/get-docker.sh"
  verify_sha256 "$work/get-docker.sh" "$GET_DOCKER_SHA256"
  elevate sh "$work/get-docker.sh"
  rm -rf "$work"
  record_runtime_owner pesto
}

grant_linux_access() {
  user_name="${USER:-$(id -un)}"
  elevate usermod -aG docker "$user_name" || true
  if command -v setfacl >/dev/null 2>&1 && [ -S /var/run/docker.sock ]; then
    elevate setfacl -m "u:${user_name}:rw" /var/run/docker.sock || true
  fi
}

start_linux_runtime() {
  if docker_ready; then
    return 0
  fi
  if command -v docker >/dev/null 2>&1; then
    elevate systemctl enable --now docker || elevate service docker start || true
    grant_linux_access
  fi
  if docker_ready; then
    return 0
  fi
  if command -v sg >/dev/null 2>&1 && sg docker -c "docker info" >/dev/null 2>&1; then
    return 0
  fi
  wait_for_docker
}

os_name="$(uname -s)"
prepend_runtime_path

if [ "$DRY_RUN" -eq 1 ]; then
  log "dry-run: os=$os_name"
  if docker_ready; then
    log "dry-run: runtime is ready"
  elif command -v docker >/dev/null 2>&1; then
    log "dry-run: runtime is installed but not running"
  else
    log "dry-run: runtime is not installed"
  fi
  if [ "$NO_INSTALL" -eq 1 ]; then
    log "dry-run: would not install a runtime"
  elif [ "$os_name" = "Darwin" ]; then
    print_macos_plan
    log "dry-run: would install the runtime if it is missing"
  elif [ "$os_name" = "Linux" ]; then
    print_linux_plan
    log "dry-run: would install the runtime if it is missing"
  else
    fail "This runtime helper supports macOS and Linux."
  fi
  if [ "${PESTO_RUNTIME_VERIFY_DOWNLOAD:-}" = "1" ] && [ "$os_name" = "Darwin" ]; then
    work="${TMPDIR:-/tmp}/pesto-runtime-verify-$$"
    mkdir -p "$work"
    arch="$(macos_arch)"
    download "https://github.com/abiosoft/colima/releases/download/v${COLIMA_VERSION}/colima-Darwin-${arch}" \
      "$work/colima"
    if [ "$arch" = "arm64" ]; then
      verify_sha256 "$work/colima" "$COLIMA_SHA_ARM64"
    else
      verify_sha256 "$work/colima" "$COLIMA_SHA_X86_64"
    fi
    rm -rf "$work"
    log "dry-run: checksum verified"
  fi
  exit 0
fi

case "$os_name" in
  Darwin|Linux) ;;
  *) fail "This runtime helper supports macOS and Linux." ;;
esac

if docker_ready; then
  log "pesto-setup: runtime-ready"
  exit 0
fi

if [ "$NO_INSTALL" -eq 1 ]; then
  if ! command -v docker >/dev/null 2>&1; then
    fail "The container runtime is not installed."
  fi
  fail "The container runtime is not running."
fi

if [ "$os_name" = "Darwin" ]; then
  if ! command -v docker >/dev/null 2>&1 || ! command -v colima >/dev/null 2>&1; then
    if ! docker_ready; then
      install_macos_runtime
    fi
  fi
  start_macos_runtime || fail "Pesto could not start. Try again."
else
  if ! command -v docker >/dev/null 2>&1; then
    install_linux_runtime
  fi
  start_linux_runtime || fail "Pesto could not start. Try again."
fi

if docker_ready; then
  log "pesto-setup: runtime-ready"
  exit 0
fi

if [ "$os_name" = "Linux" ] && command -v sg >/dev/null 2>&1 && sg docker -c "docker info" >/dev/null 2>&1; then
  log "pesto-setup: runtime-ready"
  exit 0
fi

fail "Pesto could not finish setup. Try again."

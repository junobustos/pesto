#!/bin/sh
# Host installer. Starts the Pesto server and prints the URL and admin key
# for clients. Safe to rerun: an existing working key is kept. When the
# container runtime is missing, this installer installs and starts it.
# Pass --no-install-runtime to keep the older check-only behavior.
# sudo is used only after a prompt on /dev/tty, or once for the runtime.
# This installer runs the host on macOS and Linux. On Linux x86_64 it also
# installs the pesto CLI from the same release.
set -eu

NO_INSTALL_RUNTIME=0
for arg in "$@"; do
  case "$arg" in
    --no-install-runtime) NO_INSTALL_RUNTIME=1 ;;
    --dry-run) PESTO_HOST_DRY_RUN=1 ;;
  esac
done
if [ "$NO_INSTALL_RUNTIME" -eq 1 ]; then
  PESTO_NO_INSTALL_RUNTIME=1
  export PESTO_NO_INSTALL_RUNTIME
fi

# Follow GitHub's latest normal release. Set PESTO_RELEASE_TAG to install a
# specific tag.
if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
  export PESTO_RELEASE_TAG
fi

case "$(uname -s)" in
  Linux|Darwin) ;;
  *)
    echo "This host installer does not support $(uname -s). On Windows, use scripts/install-host.ps1." >&2
    exit 1
    ;;
esac

# macOS never uses sudo. /usr/local/bin is used only when it already exists
# and is writable. Otherwise the commands go in ~/.local/bin. A rerun updates
# every writable copy so an older install is not left first on PATH.
NEED_ZSH_PATH=0
INSTALLED_BIN_DIR=""

bin_dir_on_path() {
  case ":${PATH}:" in
    *":$1:"*) return 0 ;;
    *) return 1 ;;
  esac
}

install_macos_bin() {
  src="$1"
  name="$2"
  homebin="$HOME/.local/bin"
  system_bin="${PESTO_SYSTEM_BIN:-/usr/local/bin}"
  if [ -d "$system_bin" ] && [ -w "$system_bin" ]; then
    install -m 0755 "$src" "$system_bin/$name"
    INSTALLED_BIN_DIR="$system_bin"
  else
    mkdir -p "$homebin"
    install -m 0755 "$src" "$homebin/$name"
    INSTALLED_BIN_DIR="$homebin"
    if ! bin_dir_on_path "$homebin"; then
      NEED_ZSH_PATH=1
    fi
  fi
  if [ "$homebin" != "$INSTALLED_BIN_DIR" ] && [ -e "$homebin/$name" ] && [ -w "$homebin" ]; then
    install -m 0755 "$src" "$homebin/$name"
  fi
  if [ "$system_bin" != "$INSTALLED_BIN_DIR" ] && [ -e "$system_bin/$name" ] && [ -w "$system_bin" ]; then
    install -m 0755 "$src" "$system_bin/$name"
  fi
}

install_on_path() {
  src="$1"
  name="$2"
  # The desktop app has no password prompt. It never uses sudo.
  if [ "${PESTO_HOST_FROM_APP:-}" = "1" ] || [ "$(uname -s)" = "Darwin" ]; then
    install_macos_bin "$src" "$name"
    return 0
  fi
  if [ -w /usr/local/bin ]; then
    install -m 0755 "$src" "/usr/local/bin/$name"
  else
    echo "Copying $name to /usr/local/bin. sudo may ask for your password."
    sudo install -m 0755 "$src" "/usr/local/bin/$name"
  fi
}

print_zsh_path_line() {
  if [ "${NEED_ZSH_PATH:-0}" -eq 1 ]; then
    echo "Add this line to ~/.zshrc: export PATH=\"\$HOME/.local/bin:\$PATH\""
  fi
}

if [ -n "${PESTO_HOST_PLACE_ONLY:-}" ]; then
  install_on_path "$PESTO_HOST_PLACE_ONLY" "${PESTO_HOST_PLACE_NAME:?}"
  print_zsh_path_line
  exit 0
fi

linux_cli_supported() {
  case "$(uname -m)" in
    x86_64|amd64) return 0 ;;
    *) return 1 ;;
  esac
}

find_runtime_helper() {
  if [ -n "${PESTO_RUNTIME_HELPER:-}" ] && [ -f "$PESTO_RUNTIME_HELPER" ]; then
    printf '%s\n' "$PESTO_RUNTIME_HELPER"
    return 0
  fi
  case "$0" in
    /*|./*|../*) script_dir="$(dirname "$0")" ;;
    *) script_dir="" ;;
  esac
  if [ -n "$script_dir" ] && [ -f "$script_dir/ensure-runtime.sh" ]; then
    printf '%s\n' "$script_dir/ensure-runtime.sh"
    return 0
  fi
  if [ -f "./scripts/ensure-runtime.sh" ]; then
    printf '%s\n' "./scripts/ensure-runtime.sh"
    return 0
  fi
  if [ -n "${PESTO_LOCAL_ASSETS:-}" ] && [ -f "${PESTO_LOCAL_ASSETS}/ensure-runtime.sh" ]; then
    printf '%s\n' "${PESTO_LOCAL_ASSETS}/ensure-runtime.sh"
    return 0
  fi
  dest="${TMPDIR:-/tmp}/pesto-ensure-runtime.sh"
  repo="${PESTO_REPO:-junobustos/pesto}"
  if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
    url="https://github.com/${repo}/releases/download/${PESTO_RELEASE_TAG}/ensure-runtime.sh"
  else
    url="https://github.com/${repo}/releases/latest/download/ensure-runtime.sh"
  fi
  if curl -fsSL -o "$dest" "$url"; then
    printf '%s\n' "$dest"
    return 0
  fi
  return 1
}

run_runtime_helper() {
  helper="$(find_runtime_helper)" || {
    echo "This installer cannot find the runtime helper." >&2
    exit 1
  }
  if [ "$NO_INSTALL_RUNTIME" -eq 1 ]; then
    sh "$helper" --no-install-runtime "$@"
  else
    sh "$helper" "$@"
  fi
}

if [ "${PESTO_HOST_DRY_RUN:-}" = "1" ]; then
  echo "dry-run: os=$(uname -s)"
  echo "dry-run: release=${PESTO_RELEASE_TAG:-latest}"
  if [ "$NO_INSTALL_RUNTIME" -eq 1 ]; then
    run_runtime_helper --dry-run --no-install-runtime
    echo "dry-run: would not install a runtime"
  else
    run_runtime_helper --dry-run
    echo "dry-run: would install the runtime if it is missing"
  fi
  if [ "$(uname -s)" = "Darwin" ]; then
    echo "dry-run: would install the host with Docker Compose"
    if [ -d "${PESTO_SYSTEM_BIN:-/usr/local/bin}" ] && [ -w "${PESTO_SYSTEM_BIN:-/usr/local/bin}" ]; then
      echo "dry-run: would install pesto and pesto-host in ${PESTO_SYSTEM_BIN:-/usr/local/bin}"
    else
      echo "dry-run: would install pesto and pesto-host in $HOME/.local/bin"
      case ":${PATH}:" in
        *":$HOME/.local/bin:"*) ;;
        *) echo "Add this line to ~/.zshrc: export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
      esac
    fi
  else
    echo "dry-run: would install the host with Docker Compose"
    if linux_cli_supported; then
      echo "dry-run: would install pesto and pesto-host"
    else
      echo "dry-run: this CPU has no published pesto CLI, so the installer skips that binary"
    fi
  fi
  exit 0
fi

if [ "$(uname -s)" = "Linux" ] && ! linux_cli_supported; then
  PESTO_HOST_SKIP_CLI=1
  export PESTO_HOST_SKIP_CLI
fi

runtime_bin="${PESTO_RUNTIME_DIR:-$HOME/.local/share/pesto/runtime}/bin"
if [ -d "$runtime_bin" ]; then
  PATH="$runtime_bin:$PATH"
  export PATH
fi

if [ "$NO_INSTALL_RUNTIME" -eq 1 ]; then
  if ! command -v docker >/dev/null 2>&1; then
    if [ "${PESTO_HOST_FROM_APP:-}" = "1" ]; then
      echo "Pesto could not finish setup. Try again." >&2
    else
      echo "The container runtime is not installed. Rerun without --no-install-runtime, or install a Docker-compatible runtime first." >&2
    fi
    exit 1
  fi
  if ! docker info >/dev/null 2>&1; then
    if [ "${PESTO_HOST_FROM_APP:-}" = "1" ]; then
      echo "Pesto could not start. Try again." >&2
    else
      echo "The container runtime is not running. Start it, then rerun this installer." >&2
    fi
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "The container runtime is missing Compose." >&2
    exit 1
  fi
else
  echo "pesto-setup: getting-ready"
  run_runtime_helper
  if [ -d "$runtime_bin" ]; then
    PATH="$runtime_bin:$PATH"
    export PATH
  fi
  if [ -S "$HOME/.colima/default/docker.sock" ]; then
    DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
    export DOCKER_HOST
  fi
  if ! docker info >/dev/null 2>&1; then
    if [ "$(uname -s)" = "Linux" ] && command -v sg >/dev/null 2>&1 && sg docker -c "docker info" >/dev/null 2>&1; then
      if [ "${PESTO_RUNTIME_SG:-}" != "1" ]; then
        export PESTO_RUNTIME_SG=1
        exec sg docker -c "PESTO_RUNTIME_SG=1 sh \"$0\""
      fi
    fi
    echo "Pesto could not start. Try again." >&2
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "Pesto could not finish setup. Try again." >&2
    exit 1
  fi
fi

bytes="$(docker info --format '{{.MemTotal}}')"
model="qwen2.5:7b"
timeout="300"
if [ "$bytes" -lt 10737418240 ]; then
  model="qwen2.5:3b"
  timeout="600"
  echo "This computer has under 10 GiB of memory. Using $model."
fi

ROOT="${PESTO_HOST_DIR:-$HOME/.local/share/pesto/host}"
WORK="${TMPDIR:-/tmp}/pesto-host-install"
mkdir -p "$WORK" "$ROOT"
# Same fetch helper as scripts/release_fetch.sh.
pesto_token() {
  if [ -n "${GITHUB_TOKEN:-}" ]; then
    printf '%s' "$GITHUB_TOKEN"
    return 0
  fi
  if [ -n "${GH_TOKEN:-}" ]; then
    printf '%s' "$GH_TOKEN"
    return 0
  fi
  if command -v gh >/dev/null 2>&1; then
    gh auth token 2>/dev/null || true
  fi
}
pesto_asset_id() {
  # POSIX awk only. GitHub puts "id" before "name" in each object, and also
  # the other way around in compact JSON. "node_id" must not count as "id".
  awk -v want="$1" '
    function field_id(s,    i, chunk, num) {
      i = 1
      while (match(substr(s, i), /"id"[[:space:]]*:[[:space:]]*[0-9]+/)) {
        if (i + RSTART - 2 < 1 || substr(s, i + RSTART - 2, 1) !~ /[A-Za-z0-9_]/) {
          chunk = substr(s, i + RSTART - 1, RLENGTH)
          gsub(/[^0-9]/, "", chunk)
          return chunk
        }
        i = i + RSTART + RLENGTH
      }
      return ""
    }
    function field_name(s,    chunk) {
      if (!match(s, /"name"[[:space:]]*:[[:space:]]*"[^"]*"/)) return ""
      chunk = substr(s, RSTART, RLENGTH)
      sub(/^"name"[[:space:]]*:[[:space:]]*"/, "", chunk)
      sub(/"$/, "", chunk)
      return chunk
    }
    BEGIN { RS = "{"; found = 0 }
    {
      id = field_id($0)
      fname = field_name($0)
      if (fname == want && id != "") {
        print id
        found = 1
        exit
      }
    }
    END {
      if (!found) exit 1
    }
  '
}
pesto_fail_http() {
  code="$1"
  case "$code" in
    401)
      echo "GitHub rejected the token (401). Create a fine-grained token with Contents: Read-only for junobustos/pesto, then set GITHUB_TOKEN." >&2
      ;;
    404)
      echo "GitHub returned 404. That release or file was not found. Check PESTO_RELEASE_TAG and PESTO_REPO (default junobustos/pesto)." >&2
      ;;
    000|"")
      echo "Could not reach GitHub." >&2
      ;;
    *)
      echo "GitHub returned HTTP ${code}." >&2
      ;;
  esac
  exit 1
}

# Authenticated curl. The token stays in a mode 0600 config file, not in argv.
# umask is changed only in the mktemp subshell so later extracts stay readable.
pesto_curl_auth() {
  auth_dest="$1"
  shift
  auth_token="$(pesto_token || true)"
  if [ -z "$auth_token" ]; then
    echo "GITHUB_TOKEN is not set. Create a fine-grained token with Contents: Read-only, then export GITHUB_TOKEN." >&2
    exit 1
  fi
  auth_cfg="$(umask 077; mktemp)"
  printf '%s\n' "header = \"Authorization: Bearer ${auth_token}\"" > "$auth_cfg"
  # -L follows the asset host. curl does not send this header to that other host.
  auth_code="$(curl --config "$auth_cfg" -sS -L -o "$auth_dest" -w '%{http_code}' "$@" || true)"
  rm -f "$auth_cfg"
  case "$auth_code" in
    200) return 0 ;;
    *) pesto_fail_http "$auth_code" ;;
  esac
}

pesto_download() {
  name="$1"
  dest="$2"
  # CI can point this at a tarball already fetched for the commit under test.
  # Normal installs leave it unset and download from GitHub.
  if [ -n "${PESTO_LOCAL_ASSETS:-}" ]; then
    cp "${PESTO_LOCAL_ASSETS}/$name" "$dest"
    return 0
  fi
  repo="${PESTO_REPO:-junobustos/pesto}"
  token="$(pesto_token || true)"
  if [ -n "$token" ]; then
    if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
      api="https://api.github.com/repos/${repo}/releases/tags/${PESTO_RELEASE_TAG}"
    else
      api="https://api.github.com/repos/${repo}/releases/latest"
    fi
    meta="$(mktemp)"
    pesto_curl_auth "$meta" -H "Accept: application/vnd.github+json" "$api"
    id="$(pesto_asset_id "$name" < "$meta")" || id=""
    rm -f "$meta"
    if [ -z "$id" ]; then
      echo "The release did not include ${name}. The token can read the repository, but this release has no such asset." >&2
      exit 1
    fi
    pesto_curl_auth "$dest" -H "Accept: application/octet-stream" \
      "https://api.github.com/repos/${repo}/releases/assets/${id}"
    return 0
  fi
  if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
    url="https://github.com/${repo}/releases/download/${PESTO_RELEASE_TAG}/${name}"
  else
    url="https://github.com/${repo}/releases/latest/download/${name}"
  fi
  code="$(curl -sS -L -o "$dest" -w '%{http_code}' "$url" || true)"
  case "$code" in
    200) return 0 ;;
    401|404)
      pesto_fail_http "$code"
      ;;
    *)
      echo "Download failed (HTTP ${code}). If the repository is private, set GITHUB_TOKEN to a fine-grained read-only token." >&2
      exit 1
      ;;
  esac
}
fetch() {
  pesto_download "$1" "$WORK/$1"
}
check_sum() {
  name="$1"
  (
    cd "$WORK"
    line="$(grep "  ${name}\$" SHA256SUMS || true)"
    if [ -z "$line" ]; then
      echo "No checksum for $name" >&2
      exit 1
    fi
    if command -v sha256sum >/dev/null 2>&1; then
      printf '%s\n' "$line" | sha256sum -c -
    else
      printf '%s\n' "$line" | shasum -a 256 -c -
    fi
  )
}
# /usr/local/bin is on PATH for a new Ubuntu login. ~/.local/bin is not,
# until the next login. sudo is used only when that directory is not writable.
# macOS placement is install_on_path above: it never uses sudo.
case "$(uname -s)" in
  Darwin) CLI_ASSET="pesto-cli-macos-universal" ;;
  *) CLI_ASSET="pesto-cli-linux-x86_64" ;;
esac
fetch SHA256SUMS
fetch pesto-source.tar.gz
if [ "${PESTO_HOST_SKIP_CLI:-}" != "1" ]; then
  fetch "$CLI_ASSET"
fi
check_sum pesto-source.tar.gz
if [ "${PESTO_HOST_SKIP_CLI:-}" != "1" ]; then
  check_sum "$CLI_ASSET"
fi
# A private-repo install used to inherit umask 077. The image copies these
# modes as root, and the container user pesto (uid 10001) could not read them.
umask 022
rm -rf "$ROOT/src"
mkdir -p "$ROOT/src"
tar -xzf "$WORK/pesto-source.tar.gz" -C "$ROOT/src"
chmod -R u=rwX,go=rX "$ROOT/src"

install_on_path "$ROOT/src/scripts/pesto-host.sh" pesto-host
if [ "${PESTO_HOST_SKIP_CLI:-}" != "1" ]; then
  install_on_path "$WORK/$CLI_ASSET" pesto
fi

# The desktop app always sets pesto-host. Another name is only for a
# disposable test of this script, and it cannot smuggle extra arguments.
COMPOSE_PROJECT="${PESTO_COMPOSE_PROJECT:-pesto-host}"
case "$COMPOSE_PROJECT" in
  ""|-*|*[!A-Za-z0-9_-]*)
    echo "Invalid compose project." >&2
    exit 1
    ;;
esac

export PESTO_PORT=18080
export PESTO_LLM_PROVIDER=local
export PESTO_LLM_BASE_URL=http://ollama:11434/v1
export PESTO_LLM_MODEL="$model"
export PESTO_LLM_TIMEOUT="$timeout"
export PESTO_RF_CONCURRENCY=1
unset PESTO_LLM_API_KEY || true
unset GEMINI_API_KEY || true

# Prefer the published GHCR image so the first start does not rebuild the
# server from source. Fall back to a local build when the pull fails.
if [ -z "${PESTO_IMAGE:-}" ]; then
  if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
    PESTO_IMAGE="ghcr.io/junobustos/pesto-host:${PESTO_RELEASE_TAG}"
  else
    PESTO_IMAGE="ghcr.io/junobustos/pesto-host:latest"
  fi
fi
export PESTO_IMAGE
echo "pesto-setup: downloading"
echo "Pulling ${PESTO_IMAGE}."
if docker pull "$PESTO_IMAGE"; then
  # Older release Compose files still name the image pesto:local.
  docker tag "$PESTO_IMAGE" pesto:local
  echo "pesto-setup: starting"
  echo "Starting the host from the pulled image."
  docker compose -p "$COMPOSE_PROJECT" -f "$ROOT/src/docker-compose.yml" up -d
else
  echo "Could not pull ${PESTO_IMAGE}. Building from source. The first build can take several minutes."
  docker compose -p "$COMPOSE_PROJECT" -f "$ROOT/src/docker-compose.yml" up --build -d
fi

host_ready() {
  if [ "$(uname -s)" = "Darwin" ] && ! command -v python3 >/dev/null 2>&1; then
    body="$(curl -fsS --max-time 3 http://127.0.0.1:18080/health 2>/dev/null || true)"
    printf '%s' "$body" | grep -q '"status"[[:space:]]*:[[:space:]]*"ok"'
    return
  fi
  python3 -c 'import json,urllib.request,sys
try:
    body=urllib.request.urlopen("http://127.0.0.1:18080/health", timeout=3).read()
except Exception:
    sys.exit(1)
sys.exit(0 if json.loads(body).get("status")=="ok" else 1)'
}
i=0
while [ "$i" -lt 180 ]; do
  if host_ready; then
    break
  fi
  i=$((i + 1))
  sleep 2
done
if [ "$i" -eq 180 ]; then
  if [ "${PESTO_HOST_FROM_APP:-}" = "1" ]; then
    echo "The host did not become ready. Try again." >&2
  else
    echo "The host did not become ready. Check docker compose -p ${COMPOSE_PROJECT} logs." >&2
  fi
  exit 1
fi

mkdir -p "$HOME/.config/pesto"
chmod 700 "$HOME/.config/pesto"
keyfile="$HOME/.config/pesto/host-api-key"
reuse=0
saved_key_works() {
  if [ "$(uname -s)" = "Darwin" ] && ! command -v python3 >/dev/null 2>&1; then
    key="$(tr -d '\r\n' < "$1")"
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -H "X-API-Key: ${key}" http://127.0.0.1:18080/tenant || true)"
    [ "$code" = "200" ]
    return
  fi
  python3 -c 'import pathlib,urllib.request,sys
key=pathlib.Path(sys.argv[1]).read_text().strip()
req=urllib.request.Request("http://127.0.0.1:18080/tenant", headers={"X-API-Key": key})
try:
    urllib.request.urlopen(req, timeout=5)
except Exception:
    sys.exit(1)
' "$1"
}
if [ -f "$keyfile" ]; then
  if saved_key_works "$keyfile"; then
    reuse=1
  fi
fi

if [ "$reuse" -eq 0 ]; then
  created="$(docker compose -p "$COMPOSE_PROJECT" -f "$ROOT/src/docker-compose.yml" exec -T server python scripts/create_api_key.py local host --replace-label)"
  key="$(printf '%s\n' "$created" | sed -n 's/^API Key: //p' | head -n 1)"
  case "$key" in
    lk_*) ;;
    *) echo "Could not create the host key." >&2; exit 1 ;;
  esac
  (umask 077; printf '%s\n' "$key" > "$keyfile")
  chmod 600 "$keyfile"
  fresh=1
else
  fresh=0
fi

if [ "${PESTO_SKIP_MODEL:-}" = "1" ]; then
  echo "Skipping the model download."
else
  echo "Pulling $model. The first download is large."
  docker compose -p "$COMPOSE_PROJECT" -f "$ROOT/src/docker-compose.yml" exec -T ollama ollama pull "$model"
fi

echo
echo "pesto-setup: ready"
echo "Pesto host is ready on this computer."
echo "Local URL: http://127.0.0.1:18080"
if [ "$fresh" -eq 1 ]; then
  if [ "${PESTO_HOST_FROM_APP:-}" != "1" ]; then
    echo "API key: $key"
  fi
  echo "The key is stored at $keyfile (mode 600)."
else
  echo "Using the saved host key at $keyfile (mode 600). It is not printed again."
fi
if [ "$(uname -s)" = "Darwin" ] || [ "${PESTO_HOST_FROM_APP:-}" = "1" ]; then
  if [ "${PESTO_HOST_SKIP_CLI:-}" = "1" ]; then
    echo "pesto-host is in ${INSTALLED_BIN_DIR}."
  else
    echo "pesto and pesto-host are in ${INSTALLED_BIN_DIR}."
  fi
  print_zsh_path_line
elif [ "${PESTO_HOST_SKIP_CLI:-}" = "1" ]; then
  echo "pesto-host is in /usr/local/bin, which is already on PATH."
  echo "This CPU has no published pesto CLI. Use the HTTP API at http://127.0.0.1:18080."
else
  echo "pesto and pesto-host are in /usr/local/bin, which is already on PATH."
fi
if [ "${PESTO_HOST_SKIP_CLI:-}" != "1" ]; then
  echo "First memory: pesto login http://127.0.0.1:18080"
fi
echo "Give clients that URL only from this machine. For other computers:"
if [ "$(uname -s)" = "Darwin" ]; then
  echo "Install Tailscale: https://tailscale.com/download/mac"
  echo "Then open Tailscale and sign in."
else
  echo "  curl -fsSL https://tailscale.com/install.sh | sh"
  echo "  sudo tailscale up"
fi
echo "Enable MagicDNS and HTTPS certificates in the Tailscale admin console."
echo "  sudo tailscale serve --bg localhost:18080"
echo "Or once: sudo tailscale set --operator=\$USER"
echo "Then use the https://<this-computer>.<tailnet>.ts.net address. Do not use Tailscale Funnel."
echo "Stop the host with: docker compose -p ${COMPOSE_PROJECT} stop"
echo "That keeps its data. Adding down -v deletes the data."

#!/bin/sh
# Install the lite Pesto client: the desktop app and the pesto CLI.
# macOS client only. Safe to rerun. The command goes in
# /usr/local/bin when that directory is already writable, otherwise in
# ~/.local/bin, and sudo is never used on macOS. Other systems stop with a
# message before anything is downloaded.
set -eu

# Follow GitHub's latest normal release. Set PESTO_RELEASE_TAG to install a
# specific tag.
if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
  export PESTO_RELEASE_TAG
fi

# Fetch helper from scripts/release_fetch.sh, inlined so `curl | sh` works.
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

pesto_tag_name() {
  awk '
    {
      if (match($0, /"tag_name"[[:space:]]*:[[:space:]]*"[^"]*"/)) {
        chunk = substr($0, RSTART, RLENGTH)
        sub(/^"tag_name"[[:space:]]*:[[:space:]]*"/, "", chunk)
        sub(/"$/, "", chunk)
        print chunk
        exit
      }
    }
  '
}

pesto_latest_tag() {
  repo="${PESTO_REPO:-junobustos/pesto}"
  meta="$(mktemp)"
  token="$(pesto_token || true)"
  if [ -n "$token" ]; then
    pesto_curl_auth "$meta" -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/${repo}/releases/latest"
  else
    code="$(curl -sS -L -o "$meta" -w '%{http_code}' \
      -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/${repo}/releases/latest" || true)"
    case "$code" in
      200) ;;
      401|404)
        rm -f "$meta"
        pesto_fail_http "$code"
        ;;
      *)
        rm -f "$meta"
        echo "Could not read the latest release (HTTP ${code})." >&2
        exit 1
        ;;
    esac
  fi
  tag="$(pesto_tag_name < "$meta")"
  rm -f "$meta"
  if [ -z "$tag" ]; then
    echo "The latest release did not include a tag name." >&2
    exit 1
  fi
  printf '%s' "$tag"
}

pesto_local_app_version() {
  awk '
    $2 ~ /^Pesto_[0-9]+\.[0-9]+\.[0-9]+_(aarch64|x64)\.dmg$/ {
      name = $2
      sub(/^Pesto_/, "", name)
      sub(/_(aarch64|x64)\.dmg$/, "", name)
      print name
      exit
    }
  ' "${PESTO_LOCAL_ASSETS}/SHA256SUMS"
}
# macOS does not put ~/.local/bin on PATH. /usr/local/bin is on PATH, including
# macOS 11, but Apple Silicon may not have the directory yet.
place_pesto_home() {
  src="$1"
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$src" "$HOME/.local/bin/pesto"
  echo "Could not write /usr/local/bin. pesto is at $HOME/.local/bin/pesto"
  echo "Add this line to ~/.zshrc, then open a new terminal:"
  echo '  export PATH="$HOME/.local/bin:$PATH"'
}

place_pesto_macos() {
  src="$1"
  system_bin="${PESTO_SYSTEM_BIN:-/usr/local/bin}"
  if [ -n "${PESTO_CLI_DIR:-}" ]; then
    target="$PESTO_CLI_DIR"
  else
    target="$system_bin"
  fi
  if [ -d "$target" ] && [ -w "$target" ]; then
    install -m 0755 "$src" "$target/pesto"
    if [ -e "$HOME/.local/bin/pesto" ] && [ -w "$HOME/.local/bin" ] && [ "$target" != "$HOME/.local/bin" ]; then
      install -m 0755 "$src" "$HOME/.local/bin/pesto"
    fi
    echo "Installed pesto in $target, which is already on PATH."
    return 0
  fi
  # A test can name a new directory whose parent is writable. Do not create
  # /usr/local/bin; that directory is used only when it is already writable.
  if [ -n "${PESTO_CLI_DIR:-}" ] && [ ! -d "$target" ]; then
    parent=$(dirname "$target")
    if [ -d "$parent" ] && [ -w "$parent" ]; then
      mkdir -p "$target"
      install -m 0755 "$src" "$target/pesto"
      echo "Installed pesto in $target, which is already on PATH."
      return 0
    fi
  fi
  mkdir -p "$HOME/.local/bin"
  install -m 0755 "$src" "$HOME/.local/bin/pesto"
  if [ "$system_bin" != "$HOME/.local/bin" ] && [ -e "$system_bin/pesto" ] && [ -w "$system_bin" ]; then
    install -m 0755 "$src" "$system_bin/pesto"
  fi
  case ":${PATH}:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "Add this line to ~/.zshrc: export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
  esac
}

place_pesto() {
  src="$1"
  if [ "$(uname -s)" = "Darwin" ]; then
    place_pesto_macos "$src"
    return 0
  fi
  target="${PESTO_CLI_DIR:-/usr/local/bin}"
  if [ ! -d "$target" ]; then
    parent=$(dirname "$target")
    if [ -d "$parent" ] && [ -w "$parent" ]; then
      mkdir -p "$target"
    else
      echo "Creating $target. sudo may ask for your password."
      if ! sudo mkdir -p "$target"; then
        place_pesto_home "$src"
        return 0
      fi
    fi
  fi
  if [ -w "$target" ]; then
    install -m 0755 "$src" "$target/pesto"
    echo "Installed pesto in $target, which is already on PATH."
    return 0
  fi
  echo "Copying pesto to $target. sudo may ask for your password."
  if sudo install -m 0755 "$src" "$target/pesto"; then
    echo "Installed pesto in $target, which is already on PATH."
    return 0
  fi
  place_pesto_home "$src"
}

# Tests set this to place one file and stop before any download.
if [ -n "${PESTO_CLIENT_PLACE_ONLY:-}" ]; then
  place_pesto "$PESTO_CLIENT_PLACE_ONLY"
  exit 0
fi

DEST="${PESTO_INSTALL_DIR:-$HOME/.local}"
WORK="${TMPDIR:-/tmp}/pesto-client-install"

fetch() {
  name="$1"
  pesto_download "$name" "$WORK/$name"
}

check() {
  name="$1"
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
}

os="$(uname -s)"
if [ "$os" != "Darwin" ]; then
  echo "This client installer installs the macOS desktop app and the macOS pesto command. This release has no desktop app for this system, so this installer stops here." >&2
  echo "The Pesto host runs on Linux and Windows. See https://litica.org/pesto/docs/self-hosting." >&2
  exit 1
fi

if [ -n "${PESTO_RELEASE_TAG:-}" ]; then
  PESTO_APP_VERSION="${PESTO_RELEASE_TAG#v}"
elif [ -n "${PESTO_LOCAL_ASSETS:-}" ]; then
  PESTO_APP_VERSION="$(pesto_local_app_version)"
else
  PESTO_APP_VERSION="$(pesto_latest_tag)"
  PESTO_APP_VERSION="${PESTO_APP_VERSION#v}"
fi
if [ -z "${PESTO_APP_VERSION:-}" ]; then
  echo "Could not determine the Pesto app version for this release." >&2
  exit 1
fi

# Rosetta shells report x86_64 on Apple Silicon, so ask the hardware.
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = "1" ]; then
  DMG="Pesto_${PESTO_APP_VERSION}_aarch64.dmg"
else
  DMG="Pesto_${PESTO_APP_VERSION}_x64.dmg"
fi

mkdir -p "$WORK" "$DEST/bin" "$HOME/Applications"
cd "$WORK"
fetch SHA256SUMS
fetch "$DMG"
fetch pesto-cli-macos-universal
check "$DMG"
check pesto-cli-macos-universal
volume="$(hdiutil attach -nobrowse "$DMG" | sed -n 's/.*\(\/Volumes\/.*\)$/\1/p' | head -n 1)"
if [ -z "$volume" ] || [ ! -d "$volume/Pesto.app" ]; then
  echo "The disk image did not contain Pesto.app" >&2
  exit 1
fi
rm -rf "$HOME/Applications/Pesto.app"
cp -R "$volume/Pesto.app" "$HOME/Applications/Pesto.app"
hdiutil detach "$volume" >/dev/null
place_pesto pesto-cli-macos-universal
echo "Installed Pesto.app in $HOME/Applications."
echo "The app is unsigned. If macOS blocks it, open System Settings, choose Privacy & Security, then click Open Anyway."
echo "This install is the client only. It does not set up a host."

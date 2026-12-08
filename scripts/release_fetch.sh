# Download one GitHub release asset.
# With GITHUB_TOKEN, GH_TOKEN, or `gh auth token`, use the release API.
# Without a token, use the public download URL.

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

"""Private release downloads use the GitHub asset API."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FETCH = ROOT / "scripts" / "release_fetch.sh"

STUB = r"""
curl() {{
  printf '%s\n' "$*" >> "{log}"
  out=""
  prev=""
  kind=""
  for arg in "$@"; do
    if [ "$prev" = "--config" ]; then
      printf 'CONFIG %s\n' "$(cat "$arg")" >> "{log}"
      printf 'MODE %s\n' "$(stat -c %a "$arg")" >> "{log}"
    fi
    if [ "$prev" = "-o" ]; then
      out=$arg
    fi
    case "$arg" in
      *releases/tags/*|*releases/latest) kind=meta ;;
      *releases/assets/*) kind=asset ;;
    esac
    prev=$arg
  done
  if [ "${{PESTO_TEST_STATUS:-}}" = "401" ]; then
    printf '401'
    return 0
  fi
  if [ "$kind" = meta ] && [ -n "$out" ]; then
    printf '%s\n' '{{"assets":[{{"name":"SHA256SUMS","id":42}}]}}' > "$out"
  fi
  if [ "$kind" = asset ] && [ -n "$out" ]; then
    printf 'ok\n' > "$out"
  fi
  printf '200'
}}
"""


def _drive(tmp_path: Path, extra: str) -> tuple[str, str, int]:
    log = tmp_path / "curl.log"
    script = tmp_path / "drive.sh"
    script.write_text(
        "#!/bin/sh\nset -eu\n" + STUB.format(log=log) + f'. "{FETCH}"\n' + extra + "\n"
    )
    result = subprocess.run(["sh", str(script)], capture_output=True, text=True)
    return log.read_text() if log.exists() else "", result.stderr, result.returncode


def test_token_downloads_through_the_asset_api(tmp_path):
    log, _err, code = _drive(
        tmp_path,
        "export GITHUB_TOKEN=synthetic-token\n"
        "export PESTO_RELEASE_TAG=v0.0.1\n"
        "export PESTO_REPO=junobustos/pesto\n"
        f'pesto_download SHA256SUMS "{tmp_path / "out"}"\n',
    )
    assert code == 0
    assert "https://api.github.com/repos/junobustos/pesto/releases/assets/42" in log
    assert "Accept: application/octet-stream" in log
    assert "Authorization: Bearer synthetic-token" in log
    assert "--config" in log
    assert "MODE 600" in log
    assert (tmp_path / "out").read_text() == "ok\n"


def test_private_download_does_not_change_umask(tmp_path):
    probe = tmp_path / "probe"
    created = tmp_path / "created"
    _log, _err, code = _drive(
        tmp_path,
        "umask 022\n"
        "export GITHUB_TOKEN=synthetic-token\n"
        "export PESTO_REPO=junobustos/pesto\n"
        f'pesto_download SHA256SUMS "{tmp_path / "out"}"\n'
        f"umask > '{probe}'\n"
        f": > '{created}'\n",
    )
    assert code == 0
    assert probe.read_text().strip() in {"022", "0022"}
    assert (created.stat().st_mode & 0o777) == 0o644


def test_local_assets_skip_the_network(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "SHA256SUMS").write_text("abc\n")
    dest = tmp_path / "out"
    log, _err, code = _drive(
        tmp_path,
        f'export PESTO_LOCAL_ASSETS="{assets}"\npesto_download SHA256SUMS "{dest}"\n',
    )
    assert code == 0
    assert log == ""
    assert dest.read_text() == "abc\n"


def test_bad_token_is_a_clear_401(tmp_path):
    _log, err, code = _drive(
        tmp_path,
        "export GITHUB_TOKEN=synthetic-token\n"
        "export PESTO_TEST_STATUS=401\n"
        "export PESTO_REPO=junobustos/pesto\n"
        f'pesto_download SHA256SUMS "{tmp_path / "out"}"\n',
    )
    assert code != 0
    assert "401" in err
    assert "token" in err.lower()


def test_public_download_url_is_unchanged_without_a_token(tmp_path):
    log, _err, code = _drive(
        tmp_path,
        "unset GITHUB_TOKEN GH_TOKEN PESTO_RELEASE_TAG\n"
        "gh() { return 1; }\n"
        "export PESTO_REPO=junobustos/pesto\n"
        f'pesto_download SHA256SUMS "{tmp_path / "out"}"\n',
    )
    assert code == 0
    assert (
        "https://github.com/junobustos/pesto/releases/latest/download/SHA256SUMS" in log
    )
    assert "application/octet-stream" not in log


def test_pretty_release_json_parses_without_python(tmp_path):
    fixture = tmp_path / "release.json"
    fixture.write_text(
        """
        {
          "id": 9,
          "name": "Pesto v0.0.1",
          "assets": [
            {
              "url": "https://api.github.com/repos/example/pesto/releases/assets/42",
              "id": 42,
              "node_id": "RA_example",
              "name": "SHA256SUMS",
              "uploader": { "id": 7, "login": "example" }
            }
          ]
        }
        """
    )
    script = tmp_path / "drive.sh"
    script.write_text(
        f"""#!/bin/sh
set -eu
. "{FETCH}"
pesto_asset_id SHA256SUMS < "{fixture}"
"""
    )
    result = subprocess.run(
        ["sh", str(script)], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "42"

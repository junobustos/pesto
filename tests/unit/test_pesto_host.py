"""pesto-host backup restarts the server when the dump fails."""

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts" / "pesto-host.sh"


def _docker(tmp_path: Path, fail: bool) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    script = bindir / "docker"
    script.write_text(
        f"""#!/bin/sh
printf '%s\\n' "$*" >> "{log}"
case "$*" in
  *pg_dump*)
    if [ "{int(fail)}" -eq 1 ]; then
      exit 1
    fi
    printf 'PGDMP'
    ;;
esac
exit 0
"""
    )
    script.chmod(0o755)
    return log


def _run(tmp_path: Path, fail: bool) -> subprocess.CompletedProcess[str]:
    host = tmp_path / "host" / "src"
    host.mkdir(parents=True)
    (host / "docker-compose.yml").write_text("name: pesto\n")
    home = tmp_path / "home"
    home.mkdir()
    _docker(tmp_path, fail)
    env = os.environ.copy()
    env["PATH"] = f"{tmp_path / 'bin'}:{env['PATH']}"
    env["HOME"] = str(home)
    env["PESTO_HOST_DIR"] = str(tmp_path / "host")
    return subprocess.run(
        [str(HELPER), "backup"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def test_failed_dump_restarts_the_server_and_drops_the_partial_file(tmp_path):
    result = _run(tmp_path, fail=True)
    assert result.returncode != 0
    log = (tmp_path / "docker.log").read_text()
    assert "stop server" in log
    assert "start server" in log
    assert list((tmp_path / "home" / "backups").glob("*.dump")) == []


def test_macos_pesto_host_finds_a_command_in_the_home_folder(tmp_path):
    bindir = tmp_path / "path"
    bindir.mkdir()
    (bindir / "uname").write_text('#!/bin/sh\nprintf "%s\\n" Darwin\n')
    (bindir / "uname").chmod(0o755)
    home = tmp_path / "home"
    home_bin = home / ".local" / "bin"
    home_bin.mkdir(parents=True)
    (home_bin / "pesto").write_text("#!/bin/sh\nexit 0\n")
    (home_bin / "pesto").chmod(0o755)
    (home_bin / "docker").write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" > '{tmp_path / 'docker.log'}'\nexit 0\n"
    )
    (home_bin / "docker").chmod(0o755)
    host = tmp_path / "host" / "src"
    host.mkdir(parents=True)
    (host / "docker-compose.yml").write_text("name: pesto\n")
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["HOME"] = str(home)
    env["PESTO_HOST_DIR"] = str(tmp_path / "host")
    result = subprocess.run(
        [str(HELPER), "status"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "compose" in (tmp_path / "docker.log").read_text()


def test_successful_backup_keeps_a_private_dump(tmp_path):
    result = _run(tmp_path, fail=False)
    assert result.returncode == 0, result.stderr
    log = (tmp_path / "docker.log").read_text()
    assert log.count("start server") == 1
    dumps = list((tmp_path / "home" / "backups").glob("*.dump"))
    assert len(dumps) == 1
    assert dumps[0].read_bytes().startswith(b"PGDMP")
    assert stat.S_IMODE(dumps[0].stat().st_mode) == 0o600

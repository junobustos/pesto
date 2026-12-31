"""Uninstall planning stays on Pesto-owned paths and resources."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNINSTALL = ROOT / "scripts" / "uninstall-host.sh"
HOST_SH = ROOT / "scripts" / "pesto-host.sh"
HOST_PS = ROOT / "scripts" / "pesto-host.ps1"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _layout(tmp_path: Path, *, runtime: bool = False) -> dict[str, Path]:
    home = tmp_path / "home"
    host = home / ".local/share/pesto/host/src"
    host.mkdir(parents=True)
    (host / "docker-compose.yml").write_text("name: pesto\n")
    scripts = host / "scripts"
    scripts.mkdir()
    (scripts / "pesto-host.sh").write_text(
        "#!/bin/sh\n# Short commands for an installed Pesto host "
        "(project pesto-host).\n"
    )
    config = home / ".config/pesto"
    config.mkdir(parents=True)
    (config / "host-api-key").write_text("lk_synthetic_uninstall_test\n")
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    pesto_host = bindir / "pesto-host"
    pesto_host.write_text(
        "#!/bin/sh\n# Short commands for an installed Pesto host "
        "(project pesto-host).\n"
    )
    pesto_host.chmod(0o755)
    pesto = bindir / "pesto"
    pesto.write_text(
        "#!/bin/sh\necho 'Pesto client. This computer does not run the server.'\n"
    )
    pesto.chmod(0o755)
    other = bindir / "not-pesto"
    other.write_text("#!/bin/sh\necho other\n")
    other.chmod(0o755)
    if runtime:
        runtime_bin = home / ".local/share/pesto/runtime/bin"
        runtime_bin.mkdir(parents=True)
        colima = runtime_bin / "colima"
        colima.write_text("#!/bin/sh\necho colima-from-pesto\n")
        colima.chmod(0o755)
        (home / ".colima/default").mkdir(parents=True)
        (home / ".colima/default/docker.sock").write_text("")
    app = home / "Library/Application Support/app.pesto.desktop"
    app.mkdir(parents=True)
    (app / "profiles.json").write_text("[]\n")
    return {
        "home": home,
        "host": host,
        "config": config,
        "bindir": bindir,
        "app": app,
    }


def _fake_docker(tmp_path: Path) -> Path:
    bindir = tmp_path / "fake-bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    _write_exec(
        bindir / "docker",
        f"""#!/bin/sh
printf '%s\\n' "$*" >> '{log}'
case "$1" in
  info) exit 0 ;;
  compose)
    shift
    case " $* " in
      *" version "*) exit 0 ;;
    esac
    exit 0
    ;;
  ps) exit 0 ;;
  volume)
    if [ "$2" = "ls" ]; then
      printf '%s\\n' pesto-host_postgres_data pesto-host_secrets other_data
      exit 0
    fi
    exit 0
    ;;
  images)
    printf '%s\\n' \\
      'ghcr.io/junobustos/pesto-host:v0.1.2 img1' \\
      'ghcr.io/junobustos/pesto-host:latest img1' \\
      'pesto:local img1' 'alpine:latest img2' \\
      'pgvector/pgvector:pg17 img3'
    exit 0
    ;;
  rmi|rm) exit 0 ;;
esac
exit 0
""",
    )
    _write_exec(bindir / "uname", "#!/bin/sh\nprintf '%s\\n' Linux\n")
    return bindir


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/sh", str(UNINSTALL), *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def _env(tmp_path: Path, home: Path, docker_bin: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{docker_bin}:/usr/bin:/bin"
    env["PESTO_UNINSTALL_ASSUME_YES"] = "1"
    return env


def test_pesto_host_exposes_uninstall_command():
    text = HOST_SH.read_text()
    assert "uninstall" in text
    assert "--delete-memories" in text
    ps = HOST_PS.read_text()
    assert "uninstall" in ps
    assert "DeleteMemories" in ps or "delete-memories" in ps


def test_windows_uninstall_clears_a_failed_docker_probe():
    helper = (ROOT / "scripts" / "uninstall-host.ps1").read_text()
    one_line = (ROOT / "scripts" / "uninstall.ps1").read_text()
    assert "$global:LASTEXITCODE = 0" in helper
    assert helper.rstrip().endswith("exit 0")
    assert one_line.rstrip().endswith("exit 0")


def test_dry_run_keep_memories_leaves_volumes(tmp_path):
    paths = _layout(tmp_path)
    docker_bin = _fake_docker(tmp_path)
    result = _run(["--dry-run"], _env(tmp_path, paths["home"], docker_bin))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "pesto-host" in out
    assert "docker-compose.yml" in out
    assert "down -v" not in out
    assert "keep" in out.lower() or "memories" in out.lower()
    assert str(paths["config"]) in out or ".config/pesto" in out
    assert "ghcr.io/junobustos/pesto-host" in out
    assert "alpine" not in out
    assert "pgvector" not in out
    log = (
        (tmp_path / "docker.log").read_text()
        if (tmp_path / "docker.log").exists()
        else ""
    )
    assert "volume rm" not in log
    assert paths["config"].exists()
    assert paths["host"].exists()


def test_dry_run_delete_memories_plans_volume_removal(tmp_path):
    paths = _layout(tmp_path)
    docker_bin = _fake_docker(tmp_path)
    result = _run(
        ["--dry-run", "--delete-memories"], _env(tmp_path, paths["home"], docker_bin)
    )
    assert result.returncode == 0, result.stderr
    assert "down -v" in result.stdout or "delete memories" in result.stdout.lower()
    assert "pesto-host_postgres_data" in result.stdout
    assert "other_data" not in result.stdout


def test_keep_mode_does_not_remove_volumes_or_foreign_cli(tmp_path):
    paths = _layout(tmp_path)
    docker_bin = _fake_docker(tmp_path)
    foreign = tmp_path / "usr-local-bin"
    foreign.mkdir()
    stranger = foreign / "pesto"
    stranger.write_text("#!/bin/sh\necho not-pesto-cli\n")
    stranger.chmod(0o755)
    env = _env(tmp_path, paths["home"], docker_bin)
    env["PESTO_SYSTEM_BIN"] = str(foreign)
    result = _run([], env)
    assert result.returncode == 0, result.stderr + result.stdout
    log = (tmp_path / "docker.log").read_text()
    assert "compose -p pesto-host" in log
    assert "down -v" not in log
    assert "other_data" not in log
    assert "alpine" not in log
    assert not (paths["bindir"] / "pesto-host").exists()
    assert not (paths["bindir"] / "pesto").exists()
    assert (paths["bindir"] / "not-pesto").exists()
    assert stranger.exists()
    assert not paths["config"].exists()
    assert not (paths["home"] / ".local/share/pesto").exists()
    assert paths["app"].exists()


def test_delete_mode_removes_only_pesto_host_volumes(tmp_path):
    paths = _layout(tmp_path)
    docker_bin = _fake_docker(tmp_path)
    result = _run(["--delete-memories"], _env(tmp_path, paths["home"], docker_bin))
    assert result.returncode == 0, result.stderr + result.stdout
    log = (tmp_path / "docker.log").read_text()
    assert "down -v" in log or "volume rm" in log
    assert "pesto-host_postgres_data" in log or "down -v" in log
    assert "other_data" not in log
    assert "ghcr.io/junobustos/pesto-host" in log
    assert "alpine:latest" not in log


def test_runtime_owned_when_colima_lives_in_pesto_runtime(tmp_path):
    paths = _layout(tmp_path, runtime=True)
    docker_bin = _fake_docker(tmp_path)
    env = _env(tmp_path, paths["home"], docker_bin)
    env["PATH"] = f"{paths['home'] / '.local/share/pesto/runtime/bin'}:{env['PATH']}"
    dry = _run(["--dry-run", "--delete-memories"], env)
    assert dry.returncode == 0, dry.stderr
    assert "runtime" in dry.stdout.lower()
    keep = _run(["--dry-run"], env)
    assert keep.returncode == 0, keep.stderr
    # Keeping memories must leave the VM that stores those volumes.
    assert "colima delete" not in keep.stdout


def test_preexisting_colima_is_not_removed(tmp_path):
    paths = _layout(tmp_path, runtime=False)
    docker_bin = _fake_docker(tmp_path)
    user_bin = tmp_path / "user-colima"
    user_bin.mkdir()
    _write_exec(user_bin / "colima", "#!/bin/sh\necho user-colima\n")
    (paths["home"] / ".colima/default").mkdir(parents=True)
    env = _env(tmp_path, paths["home"], docker_bin)
    env["PATH"] = f"{user_bin}:{env['PATH']}"
    dry = _run(["--dry-run", "--delete-memories"], env)
    assert dry.returncode == 0, dry.stderr
    assert "colima delete" not in dry.stdout
    assert "user-colima" not in dry.stdout


def test_v011_and_v012_paths_are_the_uninstall_targets(tmp_path):
    paths = _layout(tmp_path)
    docker_bin = _fake_docker(tmp_path)
    result = _run(["--dry-run"], _env(tmp_path, paths["home"], docker_bin))
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert ".local/share/pesto/host/src/docker-compose.yml" in out
    assert "pesto-host" in out
    assert ".config/pesto" in out
    assert "app.pesto.desktop" in out

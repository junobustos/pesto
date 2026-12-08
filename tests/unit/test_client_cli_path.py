"""The macOS client puts pesto on PATH, with a zsh fallback."""

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "scripts" / "install-client.sh"


def _place(tmp_path: Path, target: Path, home: Path, sudo: bool) -> str:
    src = tmp_path / "pesto-src"
    src.write_text("#!/bin/sh\necho pesto-cli\n")
    src.chmod(0o755)
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PESTO_CLI_DIR"] = str(target)
    env["PESTO_CLIENT_PLACE_ONLY"] = str(src)
    if not sudo:
        bindir = tmp_path / "fake-bin"
        bindir.mkdir()
        refusal = bindir / "sudo"
        refusal.write_text("#!/bin/sh\nexit 1\n")
        refusal.chmod(0o755)
        env["PATH"] = f"{bindir}:{env['PATH']}"
    result = subprocess.run(
        ["sh", str(INSTALLER)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_writable_directory_receives_pesto(tmp_path):
    target = tmp_path / "bin"
    output = _place(tmp_path, target, tmp_path / "home", sudo=True)
    installed = target / "pesto"
    assert installed.is_file()
    assert stat.S_IMODE(installed.stat().st_mode) == 0o755
    assert "already on PATH" in output
    assert "zshrc" not in output


def test_missing_directory_is_created_when_the_parent_is_writable(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    output = _place(tmp_path, parent / "bin", tmp_path / "home", sudo=True)
    assert (parent / "bin" / "pesto").is_file()
    assert "already on PATH" in output


def test_macos_client_never_uses_sudo_and_prints_one_zshrc_line(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text('#!/bin/sh\nprintf "%s\\n" Darwin\n')
    (bindir / "uname").chmod(0o755)
    marker = tmp_path / "sudo-called"
    sudo = bindir / "sudo"
    sudo.write_text(f"#!/bin/sh\necho sudo-called > '{marker}'\nexit 1\n")
    sudo.chmod(0o755)
    src = tmp_path / "pesto-src"
    src.write_text("#!/bin/sh\necho one\n")
    src.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    system = tmp_path / "usr-local-bin"
    system.mkdir()
    system.chmod(0o555)
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["PESTO_CLIENT_PLACE_ONLY"] = str(src)
    env["PESTO_SYSTEM_BIN"] = str(system)
    env.pop("PESTO_CLI_DIR", None)
    result = subprocess.run(
        ["/bin/sh", str(INSTALLER)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    installed = home / ".local" / "bin" / "pesto"
    assert installed.read_text() == "#!/bin/sh\necho one\n"
    assert result.stdout.count("\n") == 1
    assert (
        result.stdout.strip()
        == 'Add this line to ~/.zshrc: export PATH="$HOME/.local/bin:$PATH"'
    )
    assert not marker.exists()
    src.write_text("#!/bin/sh\necho two\n")
    env["PATH"] = f"{home / '.local' / 'bin'}:{env['PATH']}"
    again = subprocess.run(
        ["/bin/sh", str(INSTALLER)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert again.returncode == 0, again.stderr
    assert installed.read_text() == "#!/bin/sh\necho two\n"
    assert again.stdout == ""
    assert not marker.exists()


def test_refuses_sudo_and_prints_the_zshrc_line(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    home = tmp_path / "home"
    output = _place(tmp_path, locked, home, sudo=False)
    installed = home / ".local" / "bin" / "pesto"
    assert installed.is_file()
    assert 'export PATH="$HOME/.local/bin:$PATH"' in output
    assert "zshrc" in output
    assert not (locked / "pesto").exists()

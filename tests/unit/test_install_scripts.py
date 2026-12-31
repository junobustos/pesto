"""The client installer stays free of the host stack."""

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLIENT = (ROOT / "scripts" / "install-client.sh").read_text()
HOST = (ROOT / "scripts" / "install-host.sh").read_text()
HOST_PS = (ROOT / "scripts" / "install-host.ps1").read_text()
HOST_CMD = (ROOT / "scripts" / "pesto-host.ps1").read_text()
HOST_SH = (ROOT / "scripts" / "pesto-host.sh").read_text()
RELEASE = (ROOT / ".github" / "workflows" / "release-desktop.yml").read_text()
PUBLISH = (ROOT / ".github" / "workflows" / "publish-image.yml").read_text()
COMPOSE = (ROOT / "docker-compose.yml").read_text()


def _asset_parser(text: str) -> str:
    start = text.index("pesto_asset_id()")
    end = text.index("pesto_download()")
    return text[start:end]


def test_client_installer_has_no_host_dependencies():
    lowered = CLIENT.lower()
    for forbidden in (
        "docker",
        "apt-get",
        "apt install",
        "postgres",
        "ollama",
        "docker.app",
    ):
        assert forbidden not in lowered
    assert "python" not in lowered
    assert "place_pesto" in CLIENT
    assert "/usr/local/bin" in CLIENT
    assert "sudo install" in CLIENT
    assert "sudo mkdir" in CLIENT
    assert 'export PATH="$HOME/.local/bin:$PATH"' in CLIENT
    assert "awk" in CLIENT
    assert "sha256sum" in CLIENT
    assert "Pesto_${PESTO_APP_VERSION}_aarch64.dmg" in CLIENT
    assert "Pesto_${PESTO_APP_VERSION}_x64.dmg" in CLIENT
    assert 'PESTO_APP_VERSION="0.1.1"' not in CLIENT
    assert "releases/latest" in CLIENT
    assert 'PESTO_RELEASE_TAG="${PESTO_RELEASE_TAG:-v0.1.0}"' not in CLIENT
    assert 'PESTO_RELEASE_TAG="${PESTO_RELEASE_TAG:-v0.1.0}"' not in HOST
    assert "releases/latest/download" in HOST
    assert "pesto-cli-macos-universal" in CLIENT
    assert "AppImage" not in CLIENT
    assert "Open Anyway" in CLIENT
    assert "Privacy & Security" in CLIENT
    assert "right-click" not in CLIENT


def test_host_installer_uses_plain_docker_and_prompts_before_sudo():
    helper = (ROOT / "scripts" / "ensure-runtime.sh").read_text()
    assert "ensure-runtime.sh" in HOST
    assert "--no-install-runtime" in HOST
    assert "get.docker.com" in helper
    assert "c9e2607b313b7a208027fa225b9d0454e72c9ff4cd0e2c5f7a9edd8eb6a890e4" in helper
    assert "colima" in helper.lower()
    assert "qwen2.5:3b" in HOST
    assert "127.0.0.1:18080" in HOST
    assert "tailscale serve --bg localhost:18080" in HOST
    assert "--replace-label" in HOST
    assert "Docker.app" not in HOST
    assert "open -a" not in HOST
    assert "chmod 700" in HOST
    assert "It is not printed again." in HOST
    assert "pesto-host.sh" in HOST
    assert "pesto-cli-linux-x86_64" in HOST
    assert "/usr/local/bin" in HOST
    assert "sudo install" in HOST
    assert "umask 022" in HOST
    assert 'chmod -R u=rwX,go=rX "$ROOT/src"' in HOST
    tar_at = HOST.index('tar -xzf "$WORK/pesto-source.tar.gz"')
    bare_umask = [
        line
        for line in HOST[:tar_at].splitlines()
        if line.strip().startswith("umask 077")
    ]
    assert bare_umask == []
    assert "application/octet-stream" in CLIENT
    assert "releases/assets/" in CLIENT
    assert "releases/latest/download" in CLIENT
    assert 'RS = "{"' in CLIENT
    assert "python3" not in _asset_parser(CLIENT)
    assert "python3" not in _asset_parser(HOST)
    assert "PESTO_HOST_DRY_RUN" in HOST
    assert "pesto-cli-macos-universal" in HOST
    assert "would install the runtime if it is missing" in HOST
    assert "ghcr.io/junobustos/pesto-host" in HOST
    assert 'docker pull "$PESTO_IMAGE"' in HOST
    install_ps = (ROOT / "scripts" / "install.ps1").read_text()
    assert "install-host.ps1" in install_ps
    assert "PESTO_RELEASE_TAG" in install_ps
    assert "releases/latest/download/install-host.ps1" in install_ps
    assert "raw.githubusercontent.com" not in install_ps
    assert "v0.1.0" not in install_ps
    assert 'docker tag "$PESTO_IMAGE" pesto:local' in HOST
    assert "up --build -d" in HOST
    assert "${PESTO_IMAGE:-pesto:local}" in COMPOSE


def test_app_mode_does_not_install_docker_or_print_commands(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text('#!/bin/sh\nprintf "%s\\n" Darwin\n')
    (bindir / "uname").chmod(0o755)
    marker = tmp_path / "apt-called"
    (bindir / "apt-get").write_text(
        f"#!/bin/sh\necho apt-called > '{marker}'\nexit 0\n"
    )
    (bindir / "apt-get").chmod(0o755)
    (bindir / "sudo").write_text("#!/bin/sh\necho sudo-called\nexit 1\n")
    (bindir / "sudo").chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(bindir)
    env["PESTO_HOST_FROM_APP"] = "1"
    for name in (
        "PESTO_LOCAL_ASSETS",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "PESTO_COMPOSE_PROJECT",
    ):
        env.pop(name, None)
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-host.sh"), "--no-install-runtime"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "Pesto could not finish setup. Try again." in combined
    assert "lk_" not in combined
    assert "docker compose" not in combined
    assert "apt" not in combined
    assert "sudo" not in combined
    assert not marker.exists()
    executed = [
        line
        for line in HOST.splitlines()
        if re.search(r"\bdown\b", line) and not line.strip().startswith(("echo", "#"))
    ]
    assert executed == []


def test_windows_host_installer_detects_docker_and_offers_wsl():
    helper = (ROOT / "scripts" / "ensure-runtime.ps1").read_text()
    assert "ensure-runtime.ps1" in HOST_PS
    assert "NoInstallRuntime" in HOST_PS
    assert "f4466956220afa71a3faaba6ee37b695dba9ec5e26f8e59081556f107dd9f81a" in helper
    assert "install-host.sh" in HOST_PS
    assert "WSL" in HOST_PS
    assert "Linux installer" not in HOST_PS
    assert "with install-host.sh" not in HOST_PS
    assert "run install-host.sh" not in HOST_PS
    assert "would install the Linux host" not in HOST
    assert "no Linux build" not in HOST
    assert "download install-host.sh instead" not in HOST_CMD
    assert "pesto-host" in HOST_PS
    assert "PESTO_COMPOSE_PROJECT" in HOST_PS
    assert "PESTO_HOST_FROM_APP" in HOST_PS
    assert "127.0.0.1:18080" in HOST_PS
    assert "qwen2.5:3b" in HOST_PS
    assert "--replace-label" in HOST_PS
    assert "It is not printed again." in HOST_PS
    assert "pesto-host.ps1" in HOST_PS
    assert "ghcr.io/junobustos/pesto-host" in HOST_PS
    assert "docker pull $env:PESTO_IMAGE" in HOST_PS
    assert "docker tag $env:PESTO_IMAGE pesto:local" in HOST_PS
    assert "up --build -d" in HOST_PS
    assert "apt-get" not in HOST_PS
    for command in (
        "status",
        "logs",
        "doctor",
        "start",
        "stop",
        "backup",
        "rotate-key",
        "upgrade",
    ):
        assert command in HOST_CMD
    assert "pg_dump" in HOST_CMD
    assert "install-host.ps1" in RELEASE
    assert "install.ps1" in RELEASE
    assert "install-host.sh" in RELEASE
    assert "ensure-runtime.sh" in RELEASE
    assert "ensure-runtime.ps1" in RELEASE
    assert "uninstall.sh" in RELEASE
    assert "uninstall.ps1" in RELEASE
    assert "pesto-cli-linux-x86_64" in RELEASE
    assert "Pesto_${version}_aarch64.dmg" in RELEASE
    assert "Pesto_${version}_x64.dmg" in RELEASE
    assert "Pesto-macos-apple-silicon.dmg" in RELEASE
    assert "Pesto-macos-intel.dmg" in RELEASE
    assert "Pesto-linux-x86_64.AppImage" in RELEASE
    assert "Pesto-linux-x86_64.deb" in RELEASE
    assert "Pesto-macos-universal.dmg" not in RELEASE
    assert "TAURI_BUNDLER_DMG_IGNORE_CI" in RELEASE
    assert "--prerelease" in RELEASE
    assert "install-host.sh" in HOST_SH


def test_publish_image_workflow_pushes_ghcr_on_release_and_dispatch():
    assert "ghcr.io/junobustos/pesto-host" in PUBLISH
    assert "packages: write" in PUBLISH
    assert "GITHUB_TOKEN" in PUBLISH
    assert "types: [published]" in PUBLISH
    assert "workflow_dispatch:" in PUBLISH
    assert 'tags:\n      - "v*"' in PUBLISH
    assert "latest" in PUBLISH
    assert "prerelease" in PUBLISH
    memory_eval = (ROOT / ".github" / "workflows" / "memory-eval.yml").read_text()
    assert "ghcr.io/junobustos/pesto-host" not in memory_eval


def test_macos_host_installer_does_not_install_docker(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ]; then\n'
        '  printf "%s\\n" x86_64\n'
        "else\n"
        '  printf "%s\\n" Darwin\n'
        "fi\n"
    )
    (bindir / "uname").chmod(0o755)
    marker = tmp_path / "apt-called"
    (bindir / "apt-get").write_text(
        f"#!/bin/sh\necho apt-called > '{marker}'\nexit 0\n"
    )
    (bindir / "apt-get").chmod(0o755)
    env = os.environ.copy()
    # Keep the real docker client off PATH. A machine that already has Docker
    # must still be able to prove the check-only flag refuses to install it.
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir()
    for name in (
        "PESTO_LOCAL_ASSETS",
        "PESTO_HOST_DIR",
        "PESTO_SKIP_MODEL",
        "PESTO_RELEASE_TAG",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "PESTO_HOST_FROM_APP",
        "PESTO_COMPOSE_PROJECT",
    ):
        env.pop(name, None)
    result = subprocess.run(
        [
            "/bin/sh",
            str(ROOT / "scripts" / "install-host.sh"),
            "--no-install-runtime",
        ],
        check=False,
        capture_output=True,
        text=True,
        env={**env, "PATH": str(bindir)},
    )
    assert result.returncode != 0
    assert "container runtime is not installed" in result.stderr
    assert not marker.exists()
    dry = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-host.sh")],
        check=False,
        capture_output=True,
        text=True,
        env={**env, "PESTO_HOST_DRY_RUN": "1"},
    )
    assert dry.returncode == 0, dry.stderr
    assert "dry-run: os=Darwin" in dry.stdout
    assert "would install the runtime if it is missing" in dry.stdout
    assert "dry-run: runtime=colima" in dry.stdout
    assert "sudo" not in dry.stdout


def _darwin_env(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text('#!/bin/sh\nprintf "%s\\n" Darwin\n')
    (bindir / "uname").chmod(0o755)
    sudo = bindir / "sudo"
    sudo.write_text(
        f"#!/bin/sh\necho sudo-called > '{tmp_path / 'sudo-called'}'\nexit 1\n"
    )
    sudo.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir()
    for name in (
        "PESTO_LOCAL_ASSETS",
        "PESTO_HOST_DIR",
        "PESTO_SKIP_MODEL",
        "PESTO_RELEASE_TAG",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "PESTO_SYSTEM_BIN",
        "PESTO_HOST_PLACE_ONLY",
        "PESTO_HOST_PLACE_NAME",
        "PESTO_HOST_FROM_APP",
        "PESTO_COMPOSE_PROJECT",
    ):
        env.pop(name, None)
    return env


def test_macos_host_installs_into_the_home_folder_without_sudo(tmp_path):
    env = _darwin_env(tmp_path)
    system = tmp_path / "usr-local-bin"
    system.mkdir()
    system.chmod(0o555)
    env["PESTO_SYSTEM_BIN"] = str(system)
    src = tmp_path / "pesto-src"
    src.write_text("#!/bin/sh\necho one\n")
    src.chmod(0o755)
    env["PESTO_HOST_PLACE_ONLY"] = str(src)
    env["PESTO_HOST_PLACE_NAME"] = "pesto"
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-host.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    installed = tmp_path / "home" / ".local" / "bin" / "pesto"
    assert installed.read_text() == "#!/bin/sh\necho one\n"
    assert 'Add this line to ~/.zshrc: export PATH="$HOME/.local/bin:$PATH"' in (
        result.stdout
    )
    assert not (tmp_path / "sudo-called").exists()
    src.write_text("#!/bin/sh\necho two\n")
    again = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-host.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert again.returncode == 0, again.stderr
    assert installed.read_text() == "#!/bin/sh\necho two\n"
    assert list((tmp_path / "home" / ".local" / "bin").iterdir()) == [installed]


def test_macos_host_uses_a_writable_system_bin_and_refreshes_the_home_copy(tmp_path):
    env = _darwin_env(tmp_path)
    system = tmp_path / "usr-local-bin"
    system.mkdir()
    env["PESTO_SYSTEM_BIN"] = str(system)
    home_bin = tmp_path / "home" / ".local" / "bin"
    home_bin.mkdir(parents=True)
    (home_bin / "pesto-host").write_text("old\n")
    src = tmp_path / "pesto-host-src"
    src.write_text("new\n")
    src.chmod(0o755)
    env["PESTO_HOST_PLACE_ONLY"] = str(src)
    env["PESTO_HOST_PLACE_NAME"] = "pesto-host"
    env["PATH"] = f"{home_bin}:{env['PATH']}"
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-host.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert (system / "pesto-host").read_text() == "new\n"
    assert (home_bin / "pesto-host").read_text() == "new\n"
    assert "zshrc" not in result.stdout
    assert not (tmp_path / "sudo-called").exists()


def test_linux_runtime_helper_dry_run_prints_pinned_installer():
    helper = ROOT / "scripts" / "ensure-runtime.sh"
    result = subprocess.run(
        ["/bin/sh", str(helper), "--dry-run"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "dry-run: os=Linux" in result.stdout
    assert "dry-run: runtime=docker-engine" in result.stdout
    assert "dry-run: installer-url=https://get.docker.com" in result.stdout
    assert (
        "c9e2607b313b7a208027fa225b9d0454e72c9ff4cd0e2c5f7a9edd8eb6a890e4"
        in result.stdout
    )


def test_linux_client_installer_stops_before_any_download(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ]; then\n'
        '  printf "%s\\n" x86_64\n'
        "else\n"
        '  printf "%s\\n" Linux\n'
        "fi\n"
    )
    (bindir / "uname").chmod(0o755)
    curl = bindir / "curl"
    curl.write_text(
        f"#!/bin/sh\necho curl-called > '{tmp_path / 'curl-called'}'\nexit 1\n"
    )
    curl.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["HOME"] = str(tmp_path)
    for name in (
        "PESTO_LOCAL_ASSETS",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "PESTO_HOST_DRY_RUN",
    ):
        env.pop(name, None)
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-client.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 1
    assert "stops here" in result.stderr
    assert "Linux and Windows" in result.stderr
    assert "https://litica.org/pesto/docs/self-hosting" in result.stderr
    assert not (tmp_path / "curl-called").exists()
    dry = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-host.sh")],
        check=False,
        capture_output=True,
        text=True,
        env={**env, "PESTO_HOST_DRY_RUN": "1"},
    )
    assert dry.returncode == 0, dry.stderr
    assert "dry-run: release=latest" in dry.stdout
    assert "would install the host with Docker Compose" in dry.stdout
    assert "would install pesto and pesto-host" in dry.stdout
    assert "stops on Linux" not in dry.stdout
    assert "PESTO_HOST_SKIP_CLI=1" in HOST
    assert "First memory: pesto login" in HOST
    assert not (tmp_path / "curl-called").exists()


def _darwin_client_env(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uname").write_text('#!/bin/sh\nprintf "%s\\n" Darwin\n')
    (bindir / "uname").chmod(0o755)
    (bindir / "sysctl").write_text('#!/bin/sh\nprintf "%s\\n" 1\n')
    (bindir / "sysctl").chmod(0o755)
    (bindir / "hdiutil").write_text("#!/bin/sh\nexit 1\n")
    (bindir / "hdiutil").chmod(0o755)
    log = tmp_path / "curl.log"
    curl = bindir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'out=""\n'
        'prev=""\n'
        'url=""\n'
        'for arg in "$@"; do\n'
        '  if [ "$prev" = "-o" ]; then out=$arg; fi\n'
        '  case "$arg" in\n'
        "    http*) url=$arg ;;\n"
        "  esac\n"
        "  prev=$arg\n"
        "done\n"
        'case "$url" in\n'
        "  *releases/latest)\n"
        '    printf \'%s\\n\' \'{"tag_name":"v0.2.0","assets":[]}\' > "$out"\n'
        "    printf 200\n"
        "    ;;\n"
        "  *)\n"
        '    printf "asset\\n" > "$out"\n'
        "    printf 200\n"
        "    ;;\n"
        "esac\n"
    )
    curl.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}:/usr/bin:/bin"
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir()
    for name in (
        "PESTO_LOCAL_ASSETS",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "PESTO_RELEASE_TAG",
        "PESTO_CLIENT_PLACE_ONLY",
    ):
        env.pop(name, None)
    return env


def test_macos_client_resolves_app_version_from_the_latest_release(tmp_path):
    env = _darwin_client_env(tmp_path)
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-client.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    log = (tmp_path / "curl.log").read_text()
    assert "https://api.github.com/repos/junobustos/pesto/releases/latest" in log
    assert "Pesto_0.2.0_aarch64.dmg" in log
    assert "Pesto_0.1.1_aarch64.dmg" not in log
    assert result.returncode != 0


def test_macos_client_keeps_the_release_tag_override(tmp_path):
    env = _darwin_client_env(tmp_path)
    env["PESTO_RELEASE_TAG"] = "v0.3.1"
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts" / "install-client.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    log = (tmp_path / "curl.log").read_text()
    assert "releases/latest" not in log
    assert "Pesto_0.3.1_aarch64.dmg" in log
    assert "releases/download/v0.3.1/" in log
    assert result.returncode != 0

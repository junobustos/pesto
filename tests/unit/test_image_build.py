"""Image-build disk guards without touching a real runner or Docker daemon."""

import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "prepare_image_disk.sh"


def runtime_run_containing(fragment):
    dockerfile = (ROOT / "Dockerfile").read_text().replace("\\\n", " ")
    runtime = dockerfile.rsplit("\nFROM ", 1)[1]
    commands = [line[4:] for line in runtime.splitlines() if line.startswith("RUN ")]
    matches = [command for command in commands if fragment in command]
    assert len(matches) == 1, f"Expected one runtime RUN containing {fragment!r}"
    return matches[0]


def test_runtime_removes_base_pip_closure_without_touching_app_venv(tmp_path):
    removed = [
        "usr/local/lib/python3.13/site-packages/pip/_vendor/msgpack/__init__.py",
        "usr/local/lib/python3.13/site-packages/pip/_vendor/urllib3/__init__.py",
        "usr/local/lib/python3.13/site-packages/pip/_vendor/pkg_resources/__init__.py",
        "usr/local/lib/python3.13/site-packages/pip-26.2.2.dist-info/METADATA",
        "usr/local/lib/python3.13/ensurepip/_bundled/pip-26.2.2-py3-none-any.whl",
        "usr/local/bin/pip",
        "usr/local/bin/pip3",
        "usr/local/bin/pip3.13",
    ]
    preserved = [
        "usr/local/bin/python3.13",
        "usr/local/lib/python3.13/json/__init__.py",
        "usr/local/lib/python3.13/site-packages/README.txt",
        "app/.venv/bin/uvicorn",
        "app/.venv/lib/python3.13/site-packages/setuptools/__init__.py",
    ]
    for name in removed + preserved:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    command = runtime_run_containing("site-packages/pip")
    # Only run this deletion command against the synthetic filesystem, never host paths.
    tokens = shlex.split(command)
    assert tokens[:2] == ["rm", "-rf"]
    assert all(token.startswith("/usr/local/") for token in tokens[2:])
    result = subprocess.run(
        ["sh", "-eu", "-c", command.replace("/usr/local/", f"{tmp_path}/usr/local/")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert all(not (tmp_path / name).exists() for name in removed)
    assert all((tmp_path / name).read_text() == name for name in preserved)


def fake_command(directory: Path, name: str, body: str) -> None:
    command = directory / name
    command.write_text("#!/bin/sh\n" + body + "\n")
    command.chmod(0o755)


@pytest.mark.parametrize("outcome", ["fixed", "old", "update-failed", "install-failed"])
def test_runtime_zlib_upgrade_checks_debian_floor_and_fails_closed(tmp_path, outcome):
    command = runtime_run_containing("apt-get update")
    floor = "1:1.3.dfsg+really1.3.1-1+deb13u1"
    assert "apt-get install -y --no-install-recommends --only-upgrade zlib1g" in command
    assert "rm -rf /var/lib/apt/lists/*" in command
    commands = tmp_path / "bin"
    commands.mkdir()
    log = tmp_path / "upgrade.log"
    fake_command(
        commands,
        "apt-get",
        'printf "apt-get %s\\n" "$*" >> "$UPGRADE_LOG"\n'
        'if [ "$OUTCOME" = "update-failed" ] && [ "$1" = update ]; then exit 1; fi\n'
        'if [ "$OUTCOME" = "install-failed" ] && [ "$1" = install ]; then exit 1; fi',
    )
    fake_command(
        commands,
        "dpkg-query",
        'test "$*" = "-W -f=\\${Version} zlib1g" || exit 2\n'
        'if [ "$OUTCOME" = old ]; then printf "1:1.3.dfsg+really1.3.1-1+b1"; '
        f'else printf "{floor}"; fi',
    )
    fake_command(
        commands,
        "dpkg",
        'printf "dpkg %s\\n" "$*" >> "$UPGRADE_LOG"\n'
        f'test "$1" = --compare-versions && test "$3" = ge && test "$4" = "{floor}" '
        '&& test "$2" = "$4"',
    )
    # Intercept every executable: this must never run apt, dpkg or rm on the host.
    # noglob keeps the Dockerfile's apt-list pattern literal. A host that
    # already has lists would otherwise expand it before the fake rm runs.
    fake_command(commands, "rm", 'printf "rm %s\\n" "$*" >> "$UPGRADE_LOG"')
    result = subprocess.run(
        ["/bin/sh", "-eu", "-c", "set -f; " + command],
        env={"PATH": str(commands), "UPGRADE_LOG": str(log), "OUTCOME": outcome},
        capture_output=True,
        text=True,
        check=False,
    )
    lines = log.read_text().splitlines()
    assert lines[0] == "apt-get update"
    if outcome == "fixed":
        assert result.returncode == 0, result.stderr
        assert lines[-1] == "rm -rf /var/lib/apt/lists/*"
    else:
        assert result.returncode != 0
        assert not any(line.startswith("rm ") for line in lines)
    if outcome == "update-failed":
        assert len(lines) == 1
    elif outcome == "install-failed":
        assert len(lines) == 2
    else:
        assert lines[2].startswith("dpkg --compare-versions ")


@pytest.fixture
def runner(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    log = tmp_path / "cleanup.log"
    # Never execute real sudo/rm, du, or Docker against the developer's machine.
    fake_command(commands, "sudo", 'printf "%s\\n" "$*" >> "$CLEANUP_LOG"')
    fake_command(commands, "du", "exit 0")
    fake_command(
        commands,
        "df",
        'printf "Filesystem 1024-blocks Used Available Capacity Mounted\\n"\n'
        'printf "disk 99999999 0 %s 0%% /\\n" "$TEST_FREE_KIB"',
    )
    env = {
        **os.environ,
        "PATH": f"{commands}:/usr/bin:/bin",
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "CLEANUP_LOG": str(log),
        "TEST_FREE_KIB": str(30 * 1024 * 1024),
    }
    return env, log


def run_script(env):
    return subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("GITHUB_ACTIONS", ""),
        ("GITHUB_ACTIONS", "false"),
        ("RUNNER_ENVIRONMENT", ""),
        ("RUNNER_ENVIRONMENT", "self-hosted"),
        ("RUNNER_OS", "macOS"),
    ],
)
def test_cleanup_refuses_non_hosted_runner(runner, setting, value):
    env, log = runner
    env[setting] = value
    result = run_script(env)
    assert result.returncode == 2
    assert "Refusing disk cleanup" in result.stderr
    assert not log.exists()


def test_cleanup_targets_only_fixed_sdk_directories(runner):
    env, log = runner
    result = run_script(env)
    assert result.returncode == 0, result.stderr
    assert log.read_text() == "rm -rf -- /usr/local/lib/android /usr/share/dotnet\n"


@pytest.mark.parametrize("free_kib", ["1000", "unknown", ""])
def test_disk_budget_fails_closed(runner, free_kib):
    env, _ = runner
    env["TEST_FREE_KIB"] = free_kib
    result = run_script(env)
    assert result.returncode == 1
    assert "24 GiB" in result.stdout or "Could not determine" in result.stderr


def test_notice_supplements_enter_image_with_package_association():
    dockerfile = (ROOT / "Dockerfile").read_text()
    integration = (ROOT / "third_party/NOTICE-INTEGRATION.md").read_text()
    copies = [line for line in integration.splitlines() if line.startswith("COPY ")]
    assert len(copies) == 7
    for copy in copies:
        assert copy in dockerfile
        assert dockerfile.index("COPY --from=builder") < dockerfile.index(copy)
        assert dockerfile.index(copy) < dockerfile.index("USER pesto")
        assert (ROOT / copy.split()[1]).exists()
    ignore = (ROOT / ".dockerignore").read_text().splitlines()
    for exception in (
        "!third_party/",
        "!third_party/python-notices/",
        "!third_party/python-notices/**",
        "!third_party/native-notices/",
        "!third_party/native-notices/**",
    ):
        assert exception in ignore
        assert (
            ignore.index("!scripts/**")
            < ignore.index(exception)
            < ignore.index("**/.env")
        )


def test_builder_uses_pdm_locked_dependencies():
    dockerfile = (ROOT / "Dockerfile").read_text()
    # PDM 2.26.6's unconstrained hishel dependency can resolve to incompatible 2.x.
    assert 'pip install --no-cache-dir "pdm[locked]==2.26.6"' in dockerfile


def test_docker_disables_download_cache_and_ci_checks_disk():
    dockerfile = (ROOT / "Dockerfile").read_text()
    workflow = (ROOT / ".github/workflows/test.yml").read_text()
    assert "PDM_NO_CACHE=1" in dockerfile
    assert "pip install --no-cache-dir" in dockerfile
    image_job = workflow.split("\n  image:", 1)[1]
    assert "runs-on: ubuntu-24.04" in image_job
    assert image_job.index(
        "bash .github/scripts/prepare_image_disk.sh"
    ) < image_job.index("docker build --progress=plain")
    assert "if: always()" in image_job
    assert "docker system df" in image_job


def test_ci_preserves_image_security_and_license_evidence():
    workflow = (ROOT / ".github/workflows/test.yml").read_text()
    image_job = workflow.split("\n  image:", 1)[1]
    assert "--scanners vuln,secret,license" in image_job
    assert "--format cyclonedx" in image_job
    assert "--network none" in image_job
    assert "actions/upload-artifact@" in image_job
    assert "if-no-files-found: error" in image_job
    assert "retention-days: 14" in image_job


def test_ci_never_uploads_raw_image_metadata():
    workflow = (ROOT / ".github/workflows/test.yml").read_text()
    image_job = workflow.split("\n  image:", 1)[1]
    assert 'raw_reports=$(mktemp -d "$RUNNER_TEMP/pesto-image-raw.XXXXXX")' in image_job
    assert (
        'docker image inspect pesto:ci > "$raw_reports/image-inspect.json"' in image_job
    )
    assert '-v "$raw_reports:/reports"' in image_job
    assert (
        'python3 .github/scripts/sanitize_image_reports.py "$raw_reports" image-reports'
        in image_job
    )
    upload = image_job.split("name: Preserve image review evidence", 1)[1]
    paths = upload.split("path: |\n", 1)[1].split("if-no-files-found:", 1)[0]
    assert paths.split() == [
        "image-reports/image-summary.json",
        "image-reports/security-and-licenses.sanitized.json",
        "image-reports/sbom.sanitized.cdx.json",
    ]
    assert '"$PWD/image-reports:/reports"' not in image_job

"""Release dependency invariants; runnable without installing project extras.

Run with ``python -m unittest discover -s tests/unit -p test_release_dependencies.py``.
These assertions guard the reviewed baseline, not a replacement for an image scan.
"""

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Fixed versions in the sanitized release scan. Keep explicit regression floors
# so a later lock refresh cannot silently reintroduce the reviewed findings.
SECURITY_FLOORS = {
    "anyio": "4.14.2",
    "authlib": "1.9.1",
    "certifi": "2026.10.18",
    "cryptography": "50.0.0",
    "dnspython": "2.9.0",
    "fastmcp": "3.4.10",
    "filelock": "4.2.1",
    "fsspec": "2026.6.0",
    "idna": "3.15",
    "mako": "1.3.12",
    "mcp": "1.28.1",
    "pillow": "13.0.0",
    "pyjwt": "2.14.0",
    "pypdf": "6.21.4",
    "python-multipart": "0.0.31",
    # Upstream PR #3807 only warns in 5.6; v6 enforces local-code trust.
    "sentence-transformers": "6.0.0",
    "setuptools": "78.1.1",
    "starlette": "1.3.1",
    "torch": "2.10.0",
    # CVE-2026-80047: v5.10 still fetches custom code before trust consent;
    # v5.22.2's load_custom_generate checks trust before caching the module.
    "transformers": "5.22.2",
    "urllib3": "2.8.0",
}


def release_tuple(value):
    return tuple(int(part) for part in value.split("+", 1)[0].split("."))


class ReleaseDependenciesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        cls.lock = tomllib.loads((ROOT / "pdm.lock").read_text())

    def test_reviewed_security_floors_are_locked(self):
        packages = {}
        for package in self.lock["package"]:
            packages.setdefault(package["name"], []).append(package)
        for name, floor in SECURITY_FLOORS.items():
            with self.subTest(package=name):
                self.assertIn(name, packages)
                for package in packages[name]:
                    self.assertGreaterEqual(
                        release_tuple(package["version"]), release_tuple(floor)
                    )

    def test_cpu_torch_is_bound_to_its_upstream_index(self):
        sources = self.project["tool"]["pdm"].get("source", [])
        source = next((s for s in sources if s["name"] == "pytorch-cpu"), None)
        assert source is not None
        self.assertEqual(source["url"], "https://download.pytorch.org/whl/cpu")
        self.assertEqual(source["include_packages"], ["torch"])
        dependencies = self.project["project"]["dependencies"]
        self.assertIn("torch==2.10.0+cpu; sys_platform != 'darwin'", dependencies)
        self.assertIn("torch===2.10.0; sys_platform == 'darwin'", dependencies)

    def test_lock_resolves_platform_specific_versions_at_install(self):
        # PDM 2.26 drops root platform markers from appended lock targets.
        # Its inherit_metadata shortcut would otherwise select both torch variants.
        self.assertNotIn("inherit_metadata", self.lock["metadata"]["strategy"])

    def test_lock_has_no_cuda_or_triton(self):
        for package in self.lock["package"]:
            self.assertFalse(
                package["name"].startswith(("nvidia-", "cuda-", "triton")),
                package["name"],
            )
            # Upstream macOS metadata retains inactive Linux-only requirements.
            # The CPU wheel itself must have no CUDA requirements on any platform.
            if package["name"] == "torch" and package["version"].endswith("+cpu"):
                for dependency in package.get("dependencies", []):
                    self.assertNotRegex(dependency, r"^(nvidia-|cuda-|triton)")

    def test_unneeded_binary_and_background_task_extras_stay_absent(self):
        names = {p["name"] for p in self.lock["package"]}
        self.assertFalse(names & {"httptools", "uvloop", "pydocket", "msgpack"})
        server = self.project["project"]["optional-dependencies"]["server"]
        self.assertFalse(any(dep.startswith("uvicorn[") for dep in server))

    def test_torch_artifacts_are_hashed_cpu_wheels(self):
        packages = [p for p in self.lock["package"] if p["name"] == "torch"]
        self.assertTrue(packages)
        for package in packages:
            self.assertTrue(package["files"])
            for artifact in package["files"]:
                filename = artifact.get("file", artifact.get("url", ""))
                self.assertTrue(filename.endswith(".whl"))
                self.assertRegex(artifact["hash"], r"^sha256:[0-9a-f]{64}$")
                if "macosx" not in filename:
                    self.assertIn("+cpu-", filename)

    def test_binary_candidates_cover_supported_cpython313_platforms(self):
        from packaging.tags import cpython_tags, mac_platforms
        from packaging.utils import parse_wheel_filename

        platforms = {
            "linux-arm64": [
                f"manylinux_2_{minor}_aarch64" for minor in range(28, 16, -1)
            ],
            "linux-x86_64": [
                f"manylinux_2_{minor}_x86_64" for minor in range(28, 16, -1)
            ],
            "macos-arm64": list(mac_platforms((14, 0), "arm64")),
        }
        for target, compatible_platforms in platforms.items():
            supported = set(cpython_tags((3, 13), platforms=compatible_platforms))
            for name in ("hf-xet", "safetensors", "tokenizers", "torch"):
                with self.subTest(target=target, package=name):
                    candidates = []
                    for package in self.lock["package"]:
                        if package["name"] != name:
                            continue
                        if name == "torch" and (
                            package["version"].endswith("+cpu")
                            == target.startswith("macos")
                        ):
                            continue
                        for artifact in package.get("files", []):
                            filename = artifact.get("file", "")
                            if filename.endswith(".whl"):
                                tags = parse_wheel_filename(filename)[3]
                                if supported.intersection(tags):
                                    self.assertRegex(
                                        artifact["hash"], r"^sha256:[0-9a-f]{64}$"
                                    )
                                    candidates.append(filename)
                    self.assertTrue(candidates, f"no compatible locked wheel: {name}")

    def test_supported_features_keep_their_dependencies(self):
        project = self.project["project"]
        groups = {
            "default": project["dependencies"],
            **project["optional-dependencies"],
        }
        required = {
            "default": {"sentence-transformers", "httpx", "psycopg", "sqlalchemy"},
            "gemini": {"google-genai"},
            "server": {"fastmcp", "uvicorn", "fastapi"},
            "cli": {"rich"},
            "documents": {"python-docx", "python-pptx", "pypdf"},
        }
        for group, expected in required.items():
            names = {
                re.split(r"[\[<>=!~; ]", dep, maxsplit=1)[0] for dep in groups[group]
            }
            self.assertTrue(expected <= names, (group, expected - names))
        self.assertIn("pesto", project["scripts"])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Pure-stdlib deterministic packager for `codex-collab` release artifacts.

Generates all distributable archives under `releases/`:
  - codex-collab-plugin-v<version>.zip
  - codex-bridge.pyz
  - codex_collab-<version>-py3-none-any.whl
  - codex_collab-<version>.tar.gz
  - SHA256SUMS.txt
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import zipapp
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PKG_DIR = REPO_ROOT / "src" / "codex_collab"
RELEASES_DIR = REPO_ROOT / "releases"
VERSION = "1.0.3"
DIST_NAME = "codex_collab"
PROJECT_NAME = "codex-collab"

PLUGIN_FILES = (
    "plugin.json",
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "rules/AGENTS.md",
    "skills/codex-collab/SKILL.md",
    "skills/codex-collab/scripts/codex_bridge.py",
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _wheel_record_hash(data: bytes) -> str:
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def sync_bridge_script() -> None:
    """Keep skills/codex-collab/scripts/codex_bridge.py identical to src/codex_collab/bridge.py."""
    src_bridge = SRC_PKG_DIR / "bridge.py"
    dst_bridge = REPO_ROOT / "skills" / "codex-collab" / "scripts" / "codex_bridge.py"
    dst_bridge.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_bridge, dst_bridge)


def build_plugin_zip(out_path: Path) -> None:
    """Build flat offline Antigravity plugin + install.py ZIP bundle."""
    bundle_files = ("install.py",) + PLUGIN_FILES
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in bundle_files:
            src = REPO_ROOT / rel
            if not src.is_file():
                raise FileNotFoundError(f"Missing bundle file: {src}")
            zf.write(src, arcname=rel)


def build_zipapp(out_path: Path) -> None:
    """Build standalone PEP 441 executable Python zipapp (`codex-bridge.pyz`)."""
    with tempfile.TemporaryDirectory(prefix="codex_bridge_pyz_") as tmp:
        stage = Path(tmp) / "app"
        pkg_dst = stage / "codex_collab"
        pkg_dst.mkdir(parents=True, exist_ok=True)
        for py_name in ("__init__.py", "bridge.py", "installer.py"):
            shutil.copy2(SRC_PKG_DIR / py_name, pkg_dst / py_name)
        zipapp.create_archive(
            stage,
            target=out_path,
            interpreter="/usr/bin/env python3",
            main="codex_collab.bridge:main",
            compressed=True,
        )


def _build_metadata_text() -> str:
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    headers = [
        "Metadata-Version: 2.1",
        f"Name: {PROJECT_NAME}",
        f"Version: {VERSION}",
        "Summary: On-demand Antigravity x Local Codex collaborative testing plugin and cross-platform CLI bridge.",
        "License: MIT",
        "Requires-Python: >=3.10",
        "Keywords: antigravity,codex,openai,testing,agent,plugin,cli",
        "Classifier: Development Status :: 4 - Beta",
        "Classifier: Intended Audience :: Developers",
        "Classifier: License :: OSI Approved :: MIT License",
        "Classifier: Operating System :: OS Independent",
        "Classifier: Programming Language :: Python :: 3",
        "Classifier: Programming Language :: Python :: 3.10",
        "Classifier: Programming Language :: Python :: 3.11",
        "Classifier: Programming Language :: Python :: 3.12",
        "Classifier: Programming Language :: Python :: 3.13",
        "Description-Content-Type: text/markdown",
        "",
        readme_text,
    ]
    return "\n".join(headers)


def build_wheel(out_path: Path) -> None:
    """Build a PEP 427 compliant pure-Python universal wheel (.whl)."""
    dist_info = f"{DIST_NAME}-{VERSION}.dist-info"
    records: list[tuple[str, str, int]] = []

    def _add_bytes(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
        zf.writestr(arcname, data)
        records.append((arcname, _wheel_record_hash(data), len(data)))

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for py_name in ("__init__.py", "bridge.py", "installer.py"):
            src = SRC_PKG_DIR / py_name
            _add_bytes(zf, f"codex_collab/{py_name}", src.read_bytes())

        for rel in PLUGIN_FILES:
            src = REPO_ROOT / rel
            _add_bytes(zf, f"codex_collab/plugin_assets/{rel}", src.read_bytes())

        metadata_bytes = _build_metadata_text().encode("utf-8")
        wheel_bytes = (
            "Wheel-Version: 1.0\n"
            f"Generator: codex-collab-builder {VERSION}\n"
            "Root-Is-Purelib: true\n"
            "Tag: py3-none-any\n"
        ).encode("utf-8")
        entry_points_bytes = (
            "[console_scripts]\n"
            "codex-bridge = codex_collab.bridge:main\n"
            "codex-collab-install = codex_collab.installer:main\n"
        ).encode("utf-8")
        license_bytes = (REPO_ROOT / "LICENSE").read_bytes()

        _add_bytes(zf, f"{dist_info}/METADATA", metadata_bytes)
        _add_bytes(zf, f"{dist_info}/WHEEL", wheel_bytes)
        _add_bytes(zf, f"{dist_info}/entry_points.txt", entry_points_bytes)
        _add_bytes(zf, f"{dist_info}/LICENSE", license_bytes)

        record_lines = [f"{name},{h},{size}" for name, h, size in records]
        record_lines.append(f"{dist_info}/RECORD,,")
        record_bytes = ("\n".join(record_lines) + "\n").encode("utf-8")
        zf.writestr(f"{dist_info}/RECORD", record_bytes)


def _clean_tarinfo(ti: tarfile.TarInfo) -> tarfile.TarInfo:
    """Strip host UID/GID and username/groupname metadata from sdist tar entries."""
    ti.uid = 0
    ti.gid = 0
    ti.uname = ""
    ti.gname = ""
    return ti


def build_sdist(out_path: Path) -> None:
    """Build a standard source distribution tarball (.tar.gz)."""
    root_prefix = f"{DIST_NAME}-{VERSION}"
    sdist_files = [
        "pyproject.toml",
        "plugin.json",
        "README.md",
        "LICENSE",
        "CHANGELOG.md",
        "install.py",
        "rules/AGENTS.md",
        "skills/codex-collab/SKILL.md",
        "skills/codex-collab/scripts/codex_bridge.py",
        "src/codex_collab/__init__.py",
        "src/codex_collab/bridge.py",
        "src/codex_collab/installer.py",
        "scripts/build_packages.py",
    ]
    tests_file = REPO_ROOT / "tests" / "test_codex_bridge.py"
    if tests_file.is_file():
        sdist_files.append("tests/test_codex_bridge.py")

    with tarfile.open(out_path, "w:gz") as tf:
        pkg_info = _build_metadata_text().encode("utf-8")
        info = tarfile.TarInfo(name=f"{root_prefix}/PKG-INFO")
        info.size = len(pkg_info)
        tf.addfile(info, io.BytesIO(pkg_info))

        for rel in sdist_files:
            src = REPO_ROOT / rel
            if not src.is_file():
                raise FileNotFoundError(f"Missing sdist file: {src}")
            tf.add(src, arcname=f"{root_prefix}/{rel}", filter=_clean_tarinfo)

        for rel in PLUGIN_FILES:
            src = REPO_ROOT / rel
            tf.add(
                src,
                arcname=f"{root_prefix}/src/codex_collab/plugin_assets/{rel}",
                filter=_clean_tarinfo,
            )


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    sync_bridge_script()
    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    for stale_pattern in (
        "codex-collab-plugin-v*.zip",
        f"{DIST_NAME}-*.whl",
        f"{DIST_NAME}-*.tar.gz",
    ):
        for stale in RELEASES_DIR.glob(stale_pattern):
            stale.unlink()

    plugin_zip = RELEASES_DIR / f"codex-collab-plugin-v{VERSION}.zip"
    zipapp_path = RELEASES_DIR / "codex-bridge.pyz"
    wheel_path = RELEASES_DIR / f"{DIST_NAME}-{VERSION}-py3-none-any.whl"
    sdist_path = RELEASES_DIR / f"{DIST_NAME}-{VERSION}.tar.gz"
    checksums_path = RELEASES_DIR / "SHA256SUMS.txt"

    build_plugin_zip(plugin_zip)
    build_zipapp(zipapp_path)
    build_wheel(wheel_path)
    build_sdist(sdist_path)

    artifacts = sorted(
        [plugin_zip, zipapp_path, wheel_path, sdist_path], key=lambda p: p.name
    )
    lines: list[str] = []
    summary: dict[str, dict[str, object]] = {}
    for art in artifacts:
        data = art.read_bytes()
        digest = _sha256_bytes(data)
        lines.append(f"{digest}  {art.name}")
        summary[art.name] = {"bytes": len(data), "sha256": digest}

    checksums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "artifacts": summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

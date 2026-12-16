"""Cross-platform installer for the `codex-collab` Antigravity plugin."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
from pathlib import Path

REQUIRED_PLUGIN_FILES = (
    "plugin.json",
    "rules/AGENTS.md",
    "skills/codex-collab/SKILL.md",
    "skills/codex-collab/scripts/codex_bridge.py",
)

OPTIONAL_PLUGIN_FILES = (
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
)


def default_plugin_target() -> Path:
    """Return the default Antigravity global plugin directory for this OS."""
    return Path.home() / ".gemini" / "config" / "plugins" / "codex-collab"


def resolve_source_root() -> Path:
    """Locate bundled plugin assets (wheel package_data or source repo root)."""
    here = Path(__file__).resolve().parent
    packaged_assets = here / "plugin_assets"
    if (packaged_assets / "plugin.json").is_file():
        return packaged_assets

    repo_root = here.parents[1]
    if (repo_root / "plugin.json").is_file():
        return repo_root

    raise FileNotFoundError(
        "Unable to locate codex-collab plugin assets (plugin.json missing)."
    )


def verify_installation(target_dir: Path) -> list[str]:
    """Return a list of missing required files or manifest errors in target_dir."""
    errors: list[str] = []
    for rel in REQUIRED_PLUGIN_FILES:
        if not (target_dir / rel).is_file():
            errors.append(f"Missing file: {rel}")

    manifest_path = target_dir / "plugin.json"
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("name") != "codex-collab":
                errors.append("Invalid plugin.json: expected name='codex-collab'")
        except Exception as exc:
            errors.append(f"Invalid plugin.json: {exc}")
    return errors


def install_plugin(source_root: Path, target_dir: Path) -> dict[str, object]:
    """Copy plugin files from source_root to target_dir."""
    source_resolved = source_root.resolve()
    target_resolved = target_dir.expanduser().resolve()
    copied: list[str] = []

    if source_resolved == target_resolved:
        return {
            "ok": True,
            "action": "verify-in-place",
            "source": str(source_resolved),
            "target": str(target_resolved),
            "copiedFiles": copied,
        }

    target_resolved.mkdir(parents=True, exist_ok=True)
    for rel in REQUIRED_PLUGIN_FILES + OPTIONAL_PLUGIN_FILES:
        src = source_resolved / rel
        if not src.is_file():
            if rel in REQUIRED_PLUGIN_FILES:
                raise FileNotFoundError(f"Required plugin file missing: {src}")
            continue
        dst = target_resolved / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel)

    bridge_dst = target_resolved / "skills/codex-collab/scripts/codex_bridge.py"
    if os.name != "nt" and bridge_dst.is_file():
        mode = bridge_dst.stat().st_mode
        bridge_dst.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    return {
        "ok": True,
        "action": "install",
        "source": str(source_resolved),
        "target": str(target_resolved),
        "copiedFiles": copied,
    }


def uninstall_plugin(target_dir: Path) -> dict[str, object]:
    """Remove the installed plugin directory if present."""
    target_resolved = target_dir.expanduser().resolve()
    existed = target_resolved.exists()
    if existed:
        shutil.rmtree(target_resolved)
    return {
        "ok": True,
        "action": "uninstall",
        "target": str(target_resolved),
        "removed": existed,
    }


def main(argv: list[str] | None = None, source_override: Path | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="codex-collab-install",
        description="Install or uninstall the codex-collab Antigravity plugin.",
    )
    parser.add_argument(
        "--target",
        type=Path,
        default=default_plugin_target(),
        help="Target plugin directory (defaults to ~/.gemini/config/plugins/codex-collab).",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove the installed plugin from --target.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify installed plugin files after installation.",
    )
    args = parser.parse_args(argv)

    if args.uninstall:
        result = uninstall_plugin(args.target)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    src = source_override if source_override is not None else resolve_source_root()
    result = install_plugin(src, args.target)
    if args.verify:
        errors = verify_installation(args.target.expanduser().resolve())
        result["verified"] = len(errors) == 0
        if errors:
            result["ok"] = False
            result["errors"] = errors

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

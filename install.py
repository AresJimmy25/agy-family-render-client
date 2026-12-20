#!/usr/bin/env python3
"""Automatic global installer for agy-family-render-client.

Installs `family-render-client` globally into `~/.gemini/config/skills/family-render-client`
so every Antigravity workspace automatically detects render tasks and prompts whether to
submit to the shared Family-Render-Hub cloud GPU channel (macOS / Windows / Linux).

Python 3.9+ stdlib-only.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Optional, Sequence

SKILL_NAME = "family-render-client"
REPO_ROOT = Path(__file__).resolve().parent
SOURCE_SKILL_DIR = REPO_ROOT / "skills" / SKILL_NAME


def default_global_skills_root() -> Path:
    override = os.environ.get("AGY_GLOBAL_SKILLS_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".gemini" / "config" / "skills"


def install_global(skills_root: Optional[Path] = None) -> Path:
    if not (SOURCE_SKILL_DIR / "SKILL.md").is_file():
        raise RuntimeError("Skill source not found: {}".format(SOURCE_SKILL_DIR))
    root = (skills_root or default_global_skills_root()).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / SKILL_NAME
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(
        SOURCE_SKILL_DIR,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
    )
    return target


def uninstall_global(skills_root: Optional[Path] = None) -> bool:
    root = (skills_root or default_global_skills_root()).expanduser().resolve()
    target = root / SKILL_NAME
    if target.exists():
        shutil.rmtree(target)
        return True
    return False


def check_global(skills_root: Optional[Path] = None) -> bool:
    root = (skills_root or default_global_skills_root()).expanduser().resolve()
    target = root / SKILL_NAME
    return (target / "SKILL.md").is_file() and (target / "scripts" / "family_render_client.py").is_file()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install/upgrade `family-render-client` globally into ~/.gemini/config/skills/."
    )
    parser.add_argument(
        "--target-root",
        help="Override global skills directory (default: ~/.gemini/config/skills)",
    )
    parser.add_argument("--check", action="store_true", help="Verify global installation status")
    parser.add_argument("--uninstall", action="store_true", help="Remove global installation")
    args = parser.parse_args(argv)

    root = Path(args.target_root).expanduser().resolve() if args.target_root else default_global_skills_root()
    if args.check:
        ok = check_global(root)
        target = root / SKILL_NAME
        if ok:
            print("[OK] {} is installed globally at: {}".format(SKILL_NAME, target))
            return 0
        print("[MISSING] {} is not installed at: {}".format(SKILL_NAME, target), file=sys.stderr)
        return 1

    if args.uninstall:
        removed = uninstall_global(root)
        print("Removed {} from {}".format(SKILL_NAME, root) if removed else "Not installed at {}".format(root))
        return 0

    installed = install_global(root)
    print("[INSTALLED] {} -> {}".format(SKILL_NAME, installed))
    print("Global installation complete! Active across all Antigravity workspaces.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

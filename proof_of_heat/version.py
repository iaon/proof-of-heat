from __future__ import annotations

import os
import subprocess
from pathlib import Path

DEFAULT_VERSION = "unknown"
REPO_ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = REPO_ROOT / "VERSION"


def _get_git_commit() -> str:
    if not (REPO_ROOT / ".git").exists():
        return ""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def get_display_version() -> str:
    try:
        version = VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_VERSION
    if not version:
        return DEFAULT_VERSION

    commit = os.getenv("POH_BUILD_COMMIT", "").strip() or _get_git_commit()
    return f"{version}-{commit}" if commit else version

# -*- coding: utf-8 -*-
"""Path helpers for the new workbench.

The installed application keeps its data next to the code (``reports/``,
``decrypted/``, ...).  Development runs can point at the installed data via
``WECHAT_FORENSICS_HOME`` and keep new workbench metadata in a separate
directory via ``WECHAT_FORENSICS_WORKBENCH_DIR``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parents[2]
BASELINE_WECHAT_VERSION = "4.2.1.11"


def home_dir() -> Path:
    v = os.environ.get("WECHAT_FORENSICS_HOME", "").strip()
    return Path(v).expanduser().resolve() if v else APP_ROOT


def workbench_dir(home: Path | str | None = None) -> Path:
    v = os.environ.get("WECHAT_FORENSICS_WORKBENCH_DIR", "").strip()
    if v:
        return Path(v).expanduser().resolve()
    return (Path(home).resolve() if home else home_dir()) / "workbench"


def reports_dir(home: Path | str | None = None) -> Path:
    return (Path(home).resolve() if home else home_dir()) / "reports"


def decrypted_dir(home: Path | str | None = None) -> Path:
    return (Path(home).resolve() if home else home_dir()) / "decrypted" / "wechat"


def evidence_dir(home: Path | str | None = None) -> Path:
    return (Path(home).resolve() if home else home_dir()) / "evidence"


def as_ref(home: Path, path: Path | str) -> str:
    """Store a path relative to the tool home when possible."""
    if not path:
        return ""
    p = Path(path)
    try:
        return str(p.resolve().relative_to(Path(home).resolve()))
    except (ValueError, OSError):
        return str(p)


def resolve_ref(home: Path, ref: str) -> Path:
    if not ref:
        return Path("")
    p = Path(ref)
    if not p.is_absolute():
        p = Path(home) / p
    return p


def app_version() -> str:
    for base in (home_dir(), APP_ROOT):
        p = base / "version.json"
        if p.is_file():
            try:
                return str(json.loads(p.read_text(encoding="utf-8")).get("version") or "未知")
            except (OSError, ValueError):
                continue
    return "未知"


def app_icon() -> str:
    for base in (APP_ROOT, home_dir()):
        for name in ("app.ico", "app_icon.png"):
            p = base / name
            if p.is_file():
                return str(p)
    return ""

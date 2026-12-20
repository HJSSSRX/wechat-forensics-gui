# -*- coding: utf-8 -*-
"""Workbench object store: 微信数据包 + 案件.

This module deliberately uses only the standard library, so it can be
exercised from a small script without starting Qt.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ts_to_text(ts: Any, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(int(ts)).strftime(fmt)
    except (ValueError, OSError, OverflowError, TypeError):
        return ""


def _safe_file_part(text: str) -> str:
    text = re.sub(r'[\\/:*?"<>|\s]+', "_", (text or "").strip()).strip("._")
    return text[:60] or "未命名"


def _read_json(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class WorkbenchStore:
    """Small JSON-backed store for the M0 workbench.

    * ``packages/<id>/package.json`` — one extracted WeChat data package.
    * ``cases/<id>/case.json`` — one case, referencing packages by id.
    """

    def __init__(self, home: Path | str | None = None, root: Path | str | None = None):
        self.home = Path(home or paths.home_dir()).expanduser().resolve()
        self.root = Path(root or paths.workbench_dir(self.home)).expanduser().resolve()
        self.packages_dir = self.root / "packages"
        self.cases_dir = self.root / "cases"
        self.state_path = self.root / "state.json"
        self.packages_dir.mkdir(parents=True, exist_ok=True)
        self.cases_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ utils
    def _p(self, package_id: str) -> Path:
        return self.packages_dir / package_id / "package.json"

    def _c(self, case_id: str) -> Path:
        return self.cases_dir / case_id / "case.json"

    def resolve(self, ref: str) -> Path:
        return paths.resolve_ref(self.home, ref)

    def ref(self, path: Path | str) -> str:
        return paths.as_ref(self.home, path)

    def _state(self) -> dict:
        return _read_json(self.state_path)

    def set_state(self, **kw) -> None:
        s = self._state()
        s.update(kw)
        _atomic_json(self.state_path, s)

    # --------------------------------------------------------------- packages
    def list_packages(self) -> list[dict]:
        out: list[dict] = []
        for p in sorted(self.packages_dir.glob("*/package.json")):
            d = _read_json(p)
            if d.get("id"):
                out.append(d)
        out.sort(key=lambda d: str(d.get("created_at") or ""), reverse=True)
        return out

    def get_package(self, package_id: str) -> dict | None:
        return _read_json(self._p(package_id)) or None

    def update_package(self, package_id: str, **fields) -> dict:
        p = self.get_package(package_id)
        if not p:
            raise KeyError(package_id)
        allowed = {"name", "group", "note", "source_device", "source_phone", "media_snapshot"}
        for k, v in fields.items():
            if k in allowed:
                p[k] = str(v).strip() if v is not None else ""
        if not p.get("name"):
            p["name"] = p.get("default_name") or "未命名数据"
        p["updated_at"] = _now()
        _atomic_json(self._p(package_id), p)
        return p

    def delete_package(self, package_id: str, remove_from_cases: bool = True) -> None:
        """Remove the package record from the workbench.

        Original reports/decrypted files are not touched (evidence safety).
        """
        pdir = self.packages_dir / package_id
        if pdir.exists():
            shutil.rmtree(pdir)
        if remove_from_cases:
            for c in self.list_cases():
                pkgs = c.get("packages") or []
                nk = [x for x in pkgs if x.get("package_id") != package_id]
                if len(nk) != len(pkgs):
                    c["packages"] = nk
                    c["updated_at"] = _now()
                    self.save_case(c)

    def _all_package_names(self, exclude_id: str = "") -> set[str]:
        return {str(p.get("name") or "") for p in self.list_packages() if p.get("id") != exclude_id}

    def _unique_name(self, wanted: str, exclude_id: str = "") -> str:
        wanted = (wanted or "微信数据").strip()
        taken = self._all_package_names(exclude_id)
        if wanted not in taken:
            return wanted
        for i in range(2, 1000):
            cand = f"{wanted} ({i})"
            if cand not in taken:
                return cand
        return f"{wanted} ({uuid.uuid4().hex[:4]})"

    @staticmethod
    def _report_times(report_dir: Path) -> tuple[str, str]:
        """Return (date, time) parsed from ``<owner>_YYYYMMDD_HHMMSS``."""
        parts = report_dir.name.rsplit("_", 2)
        if len(parts) == 3 and len(parts[1]) == 8 and len(parts[2]) == 6:
            try:
                dt = datetime.strptime(parts[1] + parts[2], "%Y%m%d%H%M%S")
                return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")
            except ValueError:
                pass
        try:
            dt = datetime.fromtimestamp(report_dir.stat().st_mtime)
            return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")
        except OSError:
            return "", ""

    def _account_label(self, owner: str) -> str:
        """Find saved account label (never returns key material)."""
        root = self.home / "wechat" / "keys"
        if not owner or not root.is_dir():
            return ""
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            if not (d.name == owner or d.name.startswith(owner + "_")):
                continue
            f = d / "wechat_passphrase.json"
            if not f.is_file():
                continue
            data = _read_json(f)
            label = str(data.get("label") or "").strip()
            if label:
                return label
        return ""

    def _decrypted_for_owner(self, owner: str) -> str:
        root = self.home / "decrypted" / "wechat"
        if not owner or not root.is_dir():
            return ""
        cands = [d for d in root.iterdir() if d.is_dir() and
                 (d.name == owner or d.name.startswith(owner + "_"))]
        if not cands:
            return ""
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return self.ref(cands[0])

    def _evidence_for_owner(self, owner: str) -> str:
        root = self.home / "evidence"
        if not owner or not root.is_dir():
            return ""
        cands = [d for d in root.iterdir() if d.is_dir() and d.name.startswith(owner + "_")]
        if not cands:
            return ""
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return self.ref(cands[0])

    def _analysis_stats(self, report_dir: Path) -> tuple[dict, str]:
        """Read aggregate stats only. Returns (stats, owner)."""
        db = report_dir / "analysis.db"
        stats = {"messages": 0, "contacts": 0, "sessions": 0, "groups": 0,
                 "first": "", "last": ""}
        owner = ""
        if not db.is_file():
            return stats, owner
        try:
            c = sqlite3.connect(f"file:{db.as_posix()}?immutable=1", uri=True)
            try:
                stats["messages"] = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0] or 0
                stats["contacts"] = c.execute("SELECT COUNT(*) FROM contacts").fetchone()[0] or 0
                stats["sessions"] = c.execute(
                    "SELECT COUNT(DISTINCT session_username) FROM messages").fetchone()[0] or 0
                stats["groups"] = c.execute(
                    "SELECT COUNT(DISTINCT session_username) FROM messages "
                    "WHERE session_username LIKE '%@chatroom'").fetchone()[0] or 0
                first, last = c.execute(
                    "SELECT MIN(create_time), MAX(create_time) FROM messages").fetchone()
                stats["first"] = _ts_to_text(first)
                stats["last"] = _ts_to_text(last)
                try:
                    row = c.execute("SELECT value FROM meta WHERE key='owner'").fetchone()
                    owner = str(row[0]).strip() if row and row[0] else ""
                except sqlite3.Error:
                    owner = ""
            finally:
                c.close()
        except sqlite3.Error:
            pass
        return stats, owner

    def _owner_from_dirname(self, report_dir: Path) -> str:
        parts = report_dir.name.rsplit("_", 2)
        return parts[0] if len(parts) == 3 else report_dir.name

    def scan_report_dirs(self) -> list[Path]:
        root = self.home / "reports"
        if not root.is_dir():
            return []
        dirs = [p for p in root.iterdir() if p.is_dir() and (p / "analysis.db").is_file()]
        dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return dirs

    def add_package_from_report(self, report_dir: Path | str, name: str | None = None) -> dict:
        report_dir = Path(report_dir).expanduser().resolve()
        if not (report_dir / "analysis.db").is_file():
            raise ValueError(f"报告目录缺少 analysis.db: {report_dir}")
        for p in self.list_packages():
            old = self.resolve(str(p.get("source_report") or ""))
            if old and old.resolve() == report_dir:
                return p

        stats, owner = self._analysis_stats(report_dir)
        owner = owner or self._owner_from_dirname(report_dir)
        date, clock = self._report_times(report_dir)
        extracted_at = f"{date} {clock}".strip()
        default_name = self._account_label(owner)
        if not default_name:
            default_name = f"微信数据 {owner[-8:]}"
        # Deterministic id: duplicate imports were handled above, so a short hash
        # of the report path is stable across reloads in the same home.
        digest = hashlib.sha1(str(report_dir).encode("utf-8")).hexdigest()[:6]
        stamp = (date.replace("-", "") + "_" + clock.replace(":", "")) if date else _now().replace("-", "").replace(":", "").replace(" ", "_")[:15]
        pid = f"pkg_{stamp}_{digest}"
        final_name = name or self._unique_name(default_name)

        package = {
            "id": pid,
            "name": final_name,
            "default_name": default_name,
            "group": "",
            "note": "",
            "account": owner,
            "account_label": self._account_label(owner),
            "source_device": f"本机 · 电脑版微信 {paths.BASELINE_WECHAT_VERSION}",
            "source_phone": "",
            "source_report": self.ref(report_dir),
            "source_decrypted": self._decrypted_for_owner(owner),
            "evidence_dir": self._evidence_for_owner(owner),
            "extracted_at": extracted_at,
            "created_at": _now(),
            "updated_at": _now(),
            "stats": stats,
            "source_host": socket.gethostname(),
            "last_export_zip": "",
            "last_export_at": "",
            "media_snapshot": "",
        }
        # 导入“已有报告”时，报告本身没有媒体快照。若同一解密账号已有
        # 可用的媒体快照（同一 source_decrypted），优先复用，避免用户导入
        # 后打开还原只看到文字。若没有，打开还原时会自动补建。
        try:
            reusable = self.find_compatible_media_snapshot(package)
            if reusable:
                package["media_snapshot"] = reusable
        except Exception:  # noqa: BLE001
            pass
        _atomic_json(self._p(pid), package)
        return package

    def find_compatible_media_snapshot(self, package: dict) -> str:
        """Find an existing media snapshot for the same decrypted account.

        Imported reports do not carry a media snapshot; restore_build uses the
        account's current raw decrypted DB anyway. Reusing the latest snapshot
        whose source.decrypted_dir matches gives imported packages real media
        immediately instead of text-only placeholders.
        """
        try:
            raw = str(package.get("source_decrypted") or "").strip()
            if not raw:
                return ""
            dec = self.resolve(raw) if not Path(raw).is_absolute() else Path(raw)
            if not dec or not str(dec):
                return ""
            dec_norm = os.path.normcase(os.path.abspath(str(dec)))
            base = self.root / "media_snapshots"
            if not base.is_dir():
                return ""
            matches: list[tuple[float, str]] = []
            for d in base.iterdir():
                idx = d / "media" / "index.json"
                if not idx.is_file():
                    continue
                try:
                    j = _read_json(idx) or {}
                    src = str((j.get("source") or {}).get("decrypted_dir") or "")
                    if not src:
                        continue
                    if os.path.normcase(os.path.abspath(src)) == dec_norm:
                        matches.append((idx.stat().st_mtime, str(d)))
                except Exception:  # noqa: BLE001
                    continue
            if matches:
                matches.sort(reverse=True)
                return matches[0][1]
        except Exception:  # noqa: BLE001
            pass
        return ""

    def sync_existing_reports(self) -> list[dict]:
        """Import all existing reports that are not registered yet."""
        imported: list[dict] = []
        registered = {self.resolve(str(p.get("source_report") or "")).resolve()
                      for p in self.list_packages() if p.get("source_report")}
        for rd in self.scan_report_dirs():
            if rd.resolve() in registered:
                continue
            imported.append(self.add_package_from_report(rd))
        return imported

    def unmanaged_report_count(self) -> int:
        registered = {self.resolve(str(p.get("source_report") or "")).resolve()
                      for p in self.list_packages() if p.get("source_report")}
        return sum(1 for rd in self.scan_report_dirs() if rd.resolve() not in registered)

    def mark_exported(self, package_id: str, zip_path: str | Path, cutoff: str = "") -> dict:
        p = self.update_package(package_id)
        p["last_export_zip"] = str(zip_path)
        p["last_export_at"] = _now()
        p["last_export_cutoff"] = cutoff
        _atomic_json(self._p(package_id), p)
        return p

    # ------------------------------------------------------------------ cases
    def list_cases(self) -> list[dict]:
        out: list[dict] = []
        for p in sorted(self.cases_dir.glob("*/case.json")):
            d = _read_json(p)
            if d.get("id"):
                out.append(d)
        out.sort(key=lambda d: str(d.get("updated_at") or d.get("created_at") or ""), reverse=True)
        return out

    def get_case(self, case_id: str) -> dict | None:
        return _read_json(self._c(case_id)) or None

    def save_case(self, case: dict) -> None:
        cid = str(case.get("id") or "")
        if not cid:
            raise ValueError("case id required")
        case["updated_at"] = _now()
        _atomic_json(self._c(cid), case)

    def default_case_cache_dir(self, case_id: str) -> Path:
        return self.cases_dir / case_id / "cache"

    def propose_case_id(self) -> str:
        return "case_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]

    def create_case(self, name: str, cache_dir: str | Path | None = None,
                    case_id: str | None = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("案件名称不能为空")
        cid = case_id or self.propose_case_id()
        default_cache = self.default_case_cache_dir(cid)
        cache = Path(cache_dir).expanduser().resolve() if cache_dir else default_cache
        cache.mkdir(parents=True, exist_ok=True)
        data = {
            "id": cid,
            "name": name,
            "created_at": _now(),
            "updated_at": _now(),
            "cache_dir": str(cache),
            "packages": [],
        }
        _atomic_json(self._c(cid), data)
        return data

    def add_package_to_case(self, case_id: str, package_id: str) -> dict:
        c = self.get_case(case_id)
        if not c:
            raise KeyError(case_id)
        if not self.get_package(package_id):
            raise KeyError(package_id)
        if not any(x.get("package_id") == package_id for x in c.get("packages", [])):
            c.setdefault("packages", []).append({"package_id": package_id, "added_at": _now()})
            self.save_case(c)
        return c

    def remove_package_from_case(self, case_id: str, package_id: str) -> dict:
        c = self.get_case(case_id)
        if not c:
            raise KeyError(case_id)
        c["packages"] = [x for x in c.get("packages", []) if x.get("package_id") != package_id]
        self.save_case(c)
        return c

    def delete_case(self, case_id: str) -> None:
        d = self.cases_dir / case_id
        if d.exists():
            shutil.rmtree(d)

    def case_packages(self, case: dict) -> list[dict]:
        """Joined view for the case page; missing package refs stay visible."""
        out = []
        for ref in case.get("packages", []):
            pid = ref.get("package_id", "")
            p = self.get_package(pid)
            row = dict(p or {"id": pid, "name": "（数据包已删除）", "missing": True})
            row["added_at"] = ref.get("added_at", "")
            out.append(row)
        return out

    # ------------------------------------------------------------ guide state
    def guide_progress(self) -> dict:
        """Derive the current onboarding step from real object state."""
        packages = self.list_packages()
        cases = self.list_cases()
        exported = [p for p in packages if p.get("last_export_zip")]
        cases_with_data = [c for c in cases if c.get("packages")]
        if not packages:
            return {"step": 1, "total": 5, "key": "extract",
                    "title": "先添加一份微信数据",
                    "desc": "点击「添加微信（扫码）」，完成第一次授权提取。",
                    "action": "去添加微信", "target": "extract"}
        if not cases:
            return {"step": 2, "total": 5, "key": "case",
                    "title": "给数据起个名字，再建一个案件",
                    "desc": "在数据管理里可以重命名、分组、备注；随后到案件里新建案件。",
                    "action": "去数据管理", "target": "manage"}
        if not cases_with_data:
            return {"step": 3, "total": 5, "key": "assign",
                    "title": "把微信数据包加入案件",
                    "desc": "打开案件，点击「加入数据」，勾选刚添加的微信数据包。",
                    "action": "去案件", "target": "cases"}
        if not exported:
            return {"step": 4, "total": 5, "key": "restore",
                    "title": "展开工作栏，打开微信还原",
                    "desc": "在案件的数据行展开工作栏；看过之后可导出还原包。",
                    "action": "去微信还原", "target": "cases"}
        return {"step": 5, "total": 5, "key": "done",
                "title": "第一次还原包已导出",
                "desc": "现在可以像翻微信一样查看证据；以后可在这里添加更多数据包或案件。",
                "action": "", "target": ""}

    def set_guide_hidden(self, hidden: bool = True) -> None:
        self.set_state(guide_hidden=bool(hidden))

    def guide_hidden(self) -> bool:
        return bool(self._state().get("guide_hidden", False))

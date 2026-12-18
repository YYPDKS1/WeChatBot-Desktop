# -*- coding: utf-8 -*-
"""Backup, restore, legacy import and data statistics."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from app import paths
from app.config_store import ConfigError, reset_defaults

BACKUP_ITEMS: tuple[str, ...] = (
    "config.py",
    "prompts",
    "emojis",
    "CoreMemory",
    "Memory_Temp",
    "forum_data",
    "recurring_reminders.json",
    "chat_contexts.json",
    "user_timers.json",
    "desktop_settings.json",
    "app_settings.json",
)

LEGACY_ITEMS: tuple[str, ...] = (
    "config.py",
    "prompts",
    "emojis",
    "CoreMemory",
    "Memory_Temp",
    "forum_data",
    "recurring_reminders.json",
    "chat_contexts.json",
)


class DataOpError(RuntimeError):
    pass


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def create_backup(dest: Path | str | None = None) -> Path:
    """Create a zip backup of user data and return its path."""
    if dest is None:
        destinations = [paths.backups_dir() / f"wechatbot_backup_{_timestamp()}.zip"]
    else:
        destinations = [Path(dest)]
    out_path = destinations[0]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    root = paths.data_dir()
    included = 0
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for name in BACKUP_ITEMS:
                src = root / name
                if not src.exists():
                    continue
                if src.is_dir():
                    for file in src.rglob("*"):
                        if file.is_file():
                            rel = file.relative_to(root)
                            zf.write(file, rel.as_posix())
                            included += 1
                else:
                    zf.write(src, name)
                    included += 1
        os.replace(tmp_path, out_path)
    except Exception as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise DataOpError(f"备份失败：{exc}") from exc
    if included == 0:
        try:
            out_path.unlink()
        except OSError:
            pass
        raise DataOpError("数据目录是空的，没有可备份的内容")
    return out_path


def _safe_extract(zip_path: Path, target: Path) -> None:
    target_resolved = target.resolve()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise DataOpError(f"备份文件损坏：{bad}")
            for info in zf.infolist():
                name = info.filename
                if not name or info.is_dir():
                    continue
                normalized = Path(name)
                if normalized.is_absolute() or ".." in normalized.parts:
                    raise DataOpError("备份文件包含非法路径，已拒绝恢复")
                # Only extract known top-level user-data entries.
                top = normalized.parts[0]
                if top not in BACKUP_ITEMS and top not in LEGACY_ITEMS and top != "app_settings.json":
                    continue
                out = (target_resolved / normalized).resolve()
                if target_resolved not in out.parents:
                    raise DataOpError("备份文件包含非法路径，已拒绝恢复")
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile as exc:
        raise DataOpError("这不是有效的 ZIP 备份文件") from exc
    if not (target / "config.py").exists():
        raise DataOpError("备份中缺少 config.py，无法恢复")


def _replace_from_dir(source: Path, items: tuple[str, ...]) -> list[str]:
    root = paths.data_dir()
    restored: list[str] = []
    for name in items:
        src = source / name
        if not src.exists():
            continue
        dst = root / name
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        restored.append(name)
    return restored


def restore_backup(zip_path: Path | str) -> dict[str, Any]:
    """Restore data from a zip backup.  A safety backup is created first."""
    src = Path(zip_path)
    if not src.exists():
        raise DataOpError("备份文件不存在")
    safety: Path | None = None
    try:
        safety = create_backup(paths.backups_dir() / f"before_restore_{_timestamp()}.zip")
    except DataOpError:
        safety = None
    with tempfile.TemporaryDirectory(prefix="wxb_restore_") as tmp:
        tmp_dir = Path(tmp)
        _safe_extract(src, tmp_dir)
        restored = _replace_from_dir(tmp_dir, BACKUP_ITEMS)
    return {"restored": restored, "safety_backup": str(safety) if safety else ""}


def import_legacy_data(source_dir: Path | str) -> dict[str, Any]:
    """Import data from a previous WeChatBot project directory."""
    src = Path(source_dir)
    if not src.exists() or not src.is_dir():
        raise DataOpError("选择的目录不存在")
    if not (src / "config.py").exists():
        raise DataOpError("这个目录里没有 config.py，不像是旧版 WeChatBot 的数据目录")
    safety: Path | None = None
    try:
        safety = create_backup(paths.backups_dir() / f"before_import_{_timestamp()}.zip")
    except DataOpError:
        safety = None
    restored = _replace_from_dir(src, LEGACY_ITEMS)
    if "config.py" not in restored:
        raise DataOpError("导入失败：未找到可导入的配置文件")
    return {"restored": restored, "safety_backup": str(safety) if safety else ""}


def reset_settings() -> dict[str, Any]:
    try:
        updated = reset_defaults()
    except ConfigError as exc:
        raise DataOpError(str(exc)) from exc
    return {"updated": len(updated)}


def list_backups() -> list[dict[str, Any]]:
    folder = paths.backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    for file in folder.glob("*.zip"):
        stat = file.stat()
        rows.append(
            {
                "path": str(file),
                "name": file.name,
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "mtime_ts": stat.st_mtime,
            }
        )
    rows.sort(key=lambda r: r["mtime_ts"], reverse=True)
    return rows


def delete_backup(path: Path | str) -> None:
    file = Path(path).resolve()
    backups = paths.backups_dir().resolve()
    if backups not in file.parents:
        raise DataOpError("只能删除备份目录中的文件")
    if file.exists():
        file.unlink()


def data_stats() -> dict[str, Any]:
    def count_files(folder: Path, pattern: str) -> int:
        try:
            return sum(1 for _ in folder.glob(pattern))
        except Exception:
            return 0

    try:
        from app.config_store import load_config

        cfg = load_config()
        listen = len(cfg.get("LISTEN_LIST", []))
    except Exception:
        listen = 0
    forum_posts = 0
    for file in paths.forum_data_dir().glob("forum_data_*.json"):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            forum_posts += len(data.get("posts", [])) if isinstance(data, dict) else 0
        except Exception:
            pass
    return {
        "listen_users": listen,
        "prompts": count_files(paths.prompts_dir(), "*.md"),
        "core_memory_files": count_files(paths.core_memory_dir(), "*_core_memory.json"),
        "temp_logs": count_files(paths.memory_temp_dir(), "*.txt"),
        "emojis": sum(1 for p in paths.emojis_dir().rglob("*") if p.is_file()) if paths.emojis_dir().exists() else 0,
        "forum_posts": forum_posts,
        "reminders": len(_safe_json_list(paths.reminders_file())),
        "data_dir": str(paths.data_dir()),
        "backup_count": len(list_backups()),
    }


def _safe_json_list(path: Path) -> list[Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def open_in_explorer(path: Path | str) -> None:
    target = Path(path)
    if not target.exists():
        return
    try:
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(target)])
    except Exception:
        pass

# -*- coding: utf-8 -*-
"""Per-chat safe workspaces.

Every conversation (WeChat chat or in-app test session) gets its own folder
under the current user's home directory::

    %USERPROFILE%\\WeChatBot\\Workspaces\\<chat-name>_<short-hash>\\

All file work performed by the AI is strictly confined to that chat workspace.
The helpers in this module enforce that confinement:

* absolute paths, drive letters, UNC paths, ``..`` and reserved device names are
  rejected;
* symlinks / junctions / other reparse points are rejected (no escaping via
  links);
* only regular files inside the workspace can be read, written, zipped or sent.

The module also provides safe document generation (Word / Excel / PowerPoint),
text reading/writing, replacement, deletion, listing and zip creation.  No
shell or arbitrary program execution is offered.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

WORKSPACE_ROOT_ENV = "WECHATBOT_WORKSPACE_ROOT"
WORKSPACE_ROOT_PARENT = ("WeChatBot", "Workspaces")

MAX_FILE_LIST = 300
MAX_TEXT_READ_CHARS = 30_000
MAX_TEXT_WRITE_BYTES = 5 * 1024 * 1024
MAX_SEND_BYTES = 25 * 1024 * 1024
MAX_DOCX_CHARS = 200_000
MAX_XLSX_ROWS = 3000
MAX_XLSX_COLS = 50
MAX_XLSX_SHEETS = 20
MAX_PPTX_SLIDES = 30
MAX_ZIP_FILES = 200
MAX_ZIP_BYTES = 80 * 1024 * 1024
MAX_PATH_PART = 100

_TEXT_EXTENSIONS = {
    ".txt", ".text", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl",
    ".xml", ".yaml", ".yml", ".html", ".htm", ".css", ".js", ".mjs", ".cjs",
    ".ts", ".tsx", ".jsx", ".py", ".java", ".c", ".h", ".cpp", ".hpp", ".cs",
    ".go", ".rs", ".php", ".rb", ".pl", ".lua", ".r", ".sql", ".ini", ".cfg",
    ".conf", ".log", ".svg", ".tex", ".rst", ".toml", ".env", ".gitignore",
}
_STRUCTURED_EXTENSIONS = {".docx", ".xlsx", ".pptx"}
_BLOCKED_WRITE_EXTENSIONS = {
    ".exe", ".msi", ".com", ".scr", ".pif", ".bat", ".cmd", ".ps1", ".psm1",
    ".vbs", ".vbe", ".wsf", ".wsh", ".hta", ".lnk", ".reg", ".dll", ".sys",
    ".drv", ".cpl", ".jar", ".jse", ".url", ".scf", ".application",
}
_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_INVALID_PART_CHARS = set('<>:"|?*')
_REPARSE_ATTR = 0x400


class WorkspaceError(ValueError):
    """A friendly, user-facing workspace error."""


# --------------------------------------------------------------------------- paths
def workspace_root() -> Path:
    """Root folder for all chat workspaces (current user's home by default)."""
    override = os.environ.get(WORKSPACE_ROOT_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home().joinpath(*WORKSPACE_ROOT_PARENT)).resolve()


def workspace_root_display() -> str:
    return str(workspace_root())


def _hash8(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:8]


def sanitize_component(name: str, *, max_len: int = 40, fallback: str = "chat") -> str:
    text = str(name or "").strip()
    text = re.sub(r"[\x00-\x1f\x7f]", "_", text)
    text = re.sub(r'[<>:"/\\|?*]', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        text = fallback
    if text.lower() in _RESERVED_NAMES:
        text = f"_{text}"
    if len(text) > max_len:
        text = text[:max_len].rstrip(" .")
    return text or fallback


def workspace_key_wechat(user: str) -> str:
    return f"wechat:{str(user)}"


def workspace_key_test(session_id: str) -> str:
    return f"test:{str(session_id)}"


def workspace_folder_name(chat_key: str) -> str:
    key = str(chat_key or "")
    if key.startswith("wechat:"):
        user = key[len("wechat:"):]
        return f"{sanitize_component(user, max_len=36, fallback='chat')}_{_hash8(key)}"
    if key.startswith("test:"):
        return f"test_{_hash8(key)}"
    return f"ws_{_hash8(key)}"


def workspace_dir(chat_key: str) -> Path:
    return workspace_root() / workspace_folder_name(chat_key)


def workspace_for_wechat(user: str) -> Path:
    return workspace_dir(workspace_key_wechat(user))


def workspace_for_test(session_id: str) -> Path:
    return workspace_dir(workspace_key_test(session_id))


def _is_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    return bool(attrs & _REPARSE_ATTR)


def _assert_no_reparse(workspace: Path, target: Path) -> None:
    """Reject links/junctions on the path between the workspace and target."""
    ws = Path(workspace)
    try:
        rel_parts = target.relative_to(ws).parts
    except ValueError:
        raise WorkspaceError("路径超出了当前聊天的工作区范围")
    cur = ws
    if _is_reparse(cur):
        raise WorkspaceError("工作区目录本身是链接/ junction，出于安全原因已拒绝访问")
    for part in rel_parts:
        cur = cur / part
        if os.path.lexists(cur) and _is_reparse(cur):
            raise WorkspaceError(f"检测到链接/快捷方式「{part}」，出于安全原因已拒绝访问工作区之外的路径")


def ensure_workspace(chat_key: str) -> Path:
    """Create (if needed) and return the chat workspace directory."""
    root = workspace_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WorkspaceError(f"无法创建工作区根目录：{exc}") from exc
    if _is_reparse(root):
        raise WorkspaceError("工作区根目录是链接/ junction，出于安全原因已拒绝使用")
    path = workspace_dir(chat_key)
    if not path.exists():
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            pass
        except OSError as exc:
            raise WorkspaceError(f"无法创建工作区：{exc}") from exc
    if not path.is_dir():
        raise WorkspaceError("工作区路径不是文件夹")
    if _is_reparse(path):
        raise WorkspaceError("工作区目录是链接/ junction，出于安全原因已拒绝使用")
    try:
        path.resolve().relative_to(root)
    except Exception as exc:
        raise WorkspaceError("工作区路径不在当前用户的工作区根目录内") from exc
    return path


def ensure_wechat_workspace(user: str) -> Path:
    return ensure_workspace(workspace_key_wechat(user))


def ensure_test_workspace(session_id: str) -> Path:
    return ensure_workspace(workspace_key_test(session_id))


def known_wechat_chats() -> list[str]:
    """All known WeChat chats: configured listens + existing contexts."""
    names: list[str] = []
    try:
        from app.config_store import load_config

        for item in load_config().get("LISTEN_LIST", []):
            if isinstance(item, (list, tuple)) and item:
                name = str(item[0]).strip()
                if name and name not in names:
                    names.append(name)
    except Exception:
        pass
    try:
        from app import contexts

        for row in contexts.list_contexts():
            name = str(row.get("user") or "").strip()
            if name and name not in names:
                names.append(name)
    except Exception:
        pass
    return names


def ensure_known_workspaces() -> list[Path]:
    """Create workspace folders for every known WeChat chat (idempotent)."""
    created: list[Path] = []
    for name in known_wechat_chats():
        try:
            created.append(ensure_wechat_workspace(name))
        except Exception:
            continue
    return created


def import_external_file(
    workspace: Path | str,
    source_path: Path | str,
    *,
    subdir: str = "uploads",
    max_bytes: int = MAX_SEND_BYTES,
) -> dict[str, Any]:
    """Copy a user-picked file (from outside) into the chat workspace.

    This is the ONLY operation that reads outside the workspace, and it is
    invoked exclusively from the desktop UI file picker (never by the AI).
    """
    ws = _require_workspace(workspace)
    src = Path(source_path)
    if not src.exists() or not src.is_file():
        raise WorkspaceError("选择的文件不存在")
    if _is_reparse(src):
        raise WorkspaceError("不支持导入链接/快捷方式文件")
    try:
        data = src.read_bytes()
    except OSError as exc:
        raise WorkspaceError(f"读取所选文件失败：{exc}") from exc
    if not data:
        raise WorkspaceError("不能导入空文件")
    if len(data) > max_bytes:
        raise WorkspaceError(f"文件过大（{len(data) / 1024 / 1024:.1f}MB），导入上限为 {max_bytes // (1024 * 1024)}MB")
    suffix = src.suffix.lower()
    if suffix in _BLOCKED_WRITE_EXTENSIONS:
        raise WorkspaceError(f"出于安全原因，不支持导入 {suffix} 类型的可执行/脚本文件")
    folder_rel = str(subdir or "").strip() or "uploads"
    folder = resolve_in_workspace(ws, folder_rel)
    if folder.exists() and not folder.is_dir():
        raise WorkspaceError("导入目录与已有文件冲突")
    _assert_no_reparse(ws, folder)
    folder.mkdir(parents=True, exist_ok=True)
    # Sanitize the original file name; keep extension.
    stem = sanitize_component(src.stem, max_len=60, fallback="file")
    safe_suffix = src.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", src.suffix or "") else ""
    candidate = folder / f"{stem}{safe_suffix}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem}_{n}{safe_suffix}"
        n += 1
    _assert_no_reparse(ws, candidate)
    _atomic_write_bytes(candidate, data)
    return {"path": _rel_posix(candidate, ws), "name": candidate.name, "size": len(data), "abs_path": str(candidate)}


def _validate_part(part: str) -> None:
    if not part or part in (".", ".."):
        raise WorkspaceError("文件名不合法")
    if part != part.rstrip(" ."):
        raise WorkspaceError(f"文件名「{part}」不能以空格或点结尾")
    if any(ch in _INVALID_PART_CHARS or ord(ch) < 32 for ch in part):
        raise WorkspaceError(f"文件名「{part}」包含不支持的字符")
    if len(part) > MAX_PATH_PART:
        raise WorkspaceError("文件名过长")
    stem = part.split(".", 1)[0].lower()
    if stem in _RESERVED_NAMES or part.lower() in _RESERVED_NAMES:
        raise WorkspaceError(f"「{part}」是 Windows 保留名称，请换一个文件名")


def resolve_in_workspace(workspace: Path | str, relative_path: str | None) -> Path:
    """Resolve *relative_path* strictly inside *workspace*.

    Raises :class:`WorkspaceError` for absolute paths, drive letters, ``..``,
    links or any result outside the workspace.
    """
    ws = Path(workspace)
    raw = str(relative_path if relative_path is not None else "").strip().strip('"').strip("'")
    raw = raw.replace("\\", "/")
    if "\x00" in raw:
        raise WorkspaceError("路径包含非法字符")
    if not raw or raw == ".":
        return ws
    if raw.startswith("~"):
        raise WorkspaceError("不允许使用 ~ 用户目录路径，请使用工作区内的相对路径")
    if raw.startswith("//") or raw.startswith("/"):
        raise WorkspaceError("不允许使用绝对路径；请只使用当前工作区内的相对路径")
    if re.match(r"^[A-Za-z]:", raw):
        raise WorkspaceError("不允许使用盘符路径；请只使用当前工作区内的相对路径")
    parts = [p for p in PurePosixPath(raw).parts if p not in ("", ".")]
    if not parts:
        return ws
    for part in parts:
        _validate_part(part)
    target = ws.joinpath(*parts)
    # Walk existing components: reject reparse points and confirm containment.
    cur = ws
    for part in parts:
        cur = cur / part
        if os.path.lexists(cur):
            if _is_reparse(cur):
                raise WorkspaceError(f"路径包含链接/快捷方式「{part}」，已拒绝访问")
        else:
            break
    resolved = target.resolve(strict=False)
    ws_resolved = ws.resolve(strict=False)
    try:
        common = os.path.commonpath([str(ws_resolved), str(resolved)])
    except ValueError as exc:
        raise WorkspaceError("路径不在当前工作区内") from exc
    if os.path.normcase(common) != os.path.normcase(str(ws_resolved)):
        raise WorkspaceError("路径超出了当前聊天的工作区范围")
    return resolved


def _require_workspace(workspace: Path | str) -> Path:
    ws = Path(workspace)
    if not ws.is_dir():
        raise WorkspaceError("工作区不存在")
    if _is_reparse(ws):
        raise WorkspaceError("工作区目录是链接/ junction，出于安全原因已拒绝访问")
    return ws.resolve()


# --------------------------------------------------------------------------- info/list
def _rel_posix(path: Path, workspace: Path) -> str:
    return path.resolve().relative_to(workspace.resolve()).as_posix()


def _file_row(path: Path, workspace: Path) -> dict[str, Any]:
    try:
        st = path.stat()
        size = int(st.st_size)
        mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        size = 0
        mtime = ""
    return {
        "path": _rel_posix(path, workspace),
        "name": path.name,
        "type": "dir" if path.is_dir() else "file",
        "size": size,
        "modified": mtime,
    }


def list_files(workspace: Path | str, subdir: str = "", *, limit: int = MAX_FILE_LIST) -> list[dict[str, Any]]:
    ws = _require_workspace(workspace)
    base = resolve_in_workspace(ws, subdir or "")
    if not base.exists():
        raise WorkspaceError("目录不存在")
    if not base.is_dir():
        raise WorkspaceError("指定路径不是文件夹")
    rows: list[dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        raise WorkspaceError(f"读取工作区目录失败：{exc}") from exc
    for entry in entries:
        if _is_reparse(entry):
            continue
        try:
            rows.append(_file_row(entry, ws))
        except Exception:
            continue
        if len(rows) >= max(1, min(int(limit or MAX_FILE_LIST), MAX_FILE_LIST)):
            break
    return rows


def workspace_info(workspace: Path | str) -> dict[str, Any]:
    ws = _require_workspace(workspace)
    files = 0
    total = 0
    for root, dirs, names in os.walk(ws):
        dirs[:] = [d for d in dirs if not _is_reparse(Path(root) / d)]
        for name in names:
            p = Path(root) / name
            if _is_reparse(p):
                continue
            try:
                files += 1
                total += p.stat().st_size
            except OSError:
                pass
    return {
        "path": str(ws),
        "file_count": files,
        "total_size": total,
        "max_send_bytes": MAX_SEND_BYTES,
        "root": str(workspace_root()),
    }


# --------------------------------------------------------------------------- reading
def _read_text_raw(path: Path, *, max_bytes: int | None = None) -> str:
    size = path.stat().st_size
    if max_bytes is not None and size > max_bytes:
        # read a bounded prefix; caller reports truncation
        with path.open("rb") as fh:
            data = fh.read(max_bytes)
    else:
        data = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _extract_docx(path: Path) -> str:
    try:
        from docx import Document
    except Exception as exc:  # pragma: no cover
        raise WorkspaceError("当前环境缺少 Word 文档解析组件") from exc
    doc = Document(str(path))
    lines: list[str] = []
    for para in doc.paragraphs:
        text = (para.text or "").strip()
        if text:
            style = str(getattr(getattr(para, "style", None), "name", "") or "")
            if style.lower().startswith("heading"):
                lines.append("#" * min(4, max(1, style.count("1") + 1)) + " " + text)
            else:
                lines.append(text)
    for table in doc.tables:
        rows = []
        for row in table.rows:
            rows.append(" | ".join((cell.text or "").strip() for cell in row.cells))
        if rows:
            lines.append("")
            lines.append("[表格]")
            lines.extend(rows)
    return "\n".join(lines)


def _extract_xlsx(path: Path) -> str:
    try:
        import openpyxl
    except Exception as exc:  # pragma: no cover
        raise WorkspaceError("当前环境缺少 Excel 解析组件") from exc
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    lines: list[str] = []
    try:
        for ws in wb.worksheets:
            lines.append(f"## 工作表：{ws.title}")
            count = 0
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v) for v in row[:MAX_XLSX_COLS]]
                if any(v.strip() for v in vals):
                    lines.append("\t".join(vals).rstrip())
                    count += 1
                if count >= 300:
                    lines.append("…（该工作表仅显示前 300 行）")
                    break
            lines.append("")
    finally:
        wb.close()
    return "\n".join(lines).strip()


def _extract_pptx(path: Path) -> str:
    try:
        from pptx import Presentation
    except Exception as exc:  # pragma: no cover
        raise WorkspaceError("当前环境缺少 PowerPoint 解析组件") from exc
    prs = Presentation(str(path))
    lines: list[str] = []
    for idx, slide in enumerate(prs.slides, 1):
        lines.append(f"## 第 {idx} 页")
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                text = (shape.text_frame.text or "").strip()
                if text:
                    lines.append(text)
        lines.append("")
    return "\n".join(lines).strip()


def read_file(workspace: Path | str, relative_path: str, *, max_chars: int = 12_000) -> dict[str, Any]:
    ws = _require_workspace(workspace)
    target = resolve_in_workspace(ws, relative_path)
    if not target.exists():
        raise WorkspaceError(f"文件不存在：{relative_path}")
    if target.is_dir():
        raise WorkspaceError("这是一个文件夹，请传入文件路径")
    if _is_reparse(target):
        raise WorkspaceError("目标文件是链接/快捷方式，已拒绝访问")
    suffix = target.suffix.lower()
    max_chars = max(500, min(int(max_chars or 12_000), MAX_TEXT_READ_CHARS))
    try:
        if suffix == ".docx":
            text = _extract_docx(target)
            kind = "docx"
        elif suffix == ".xlsx":
            text = _extract_xlsx(target)
            kind = "xlsx"
        elif suffix == ".pptx":
            text = _extract_pptx(target)
            kind = "pptx"
        elif suffix == ".zip":
            with zipfile.ZipFile(target) as zf:
                names = zf.namelist()[:200]
            text = "[压缩包内容]\n" + "\n".join(names)
            kind = "zip"
        elif suffix in _TEXT_EXTENSIONS or suffix == "":
            size = target.stat().st_size
            with target.open("rb") as fh:
                raw = fh.read(MAX_TEXT_WRITE_BYTES + 1)
            if b"\x00" in raw[:4096]:
                raise WorkspaceError("这是二进制文件，无法按文本读取")
            text = _read_text_raw(target, max_bytes=MAX_TEXT_WRITE_BYTES)
            kind = "text"
            if size > MAX_TEXT_WRITE_BYTES:
                text = text[:MAX_TEXT_WRITE_BYTES]
        else:
            raise WorkspaceError(
                "暂不支持读取该文件类型；支持文本/代码/Markdown/CSV/JSON、Word(.docx)、Excel(.xlsx)、PowerPoint(.pptx)、ZIP 列表"
            )
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"读取文件失败：{exc}") from exc
    truncated = len(text) > max_chars
    return {
        "path": _rel_posix(target, ws),
        "kind": kind,
        "size": int(target.stat().st_size),
        "truncated": truncated,
        "content": text[:max_chars],
    }


# --------------------------------------------------------------------------- writing
def _atomic_write_bytes(target: Path, data: bytes) -> None:
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    # Re-check after mkdir in case a link was introduced.
    fd, tmp_name = tempfile.mkstemp(prefix=".wbtmp_", suffix=".part", dir=str(parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _prepare_write_target(workspace: Path | str, relative_path: str, allowed_exts: set[str] | None, blocked: set[str] | None) -> tuple[Path, Path]:
    ws = _require_workspace(workspace)
    target = resolve_in_workspace(ws, relative_path)
    if target == ws:
        raise WorkspaceError("请指定文件名，不能直接写入工作区根目录")
    if target.exists() and target.is_dir():
        raise WorkspaceError("目标是一个文件夹，请指定文件名")
    if target.exists() and _is_reparse(target):
        raise WorkspaceError("目标文件是链接/快捷方式，已拒绝写入")
    suffix = target.suffix.lower()
    if blocked and suffix in blocked:
        raise WorkspaceError(f"出于安全原因，不允许生成 {suffix or '无扩展名'} 类型的文件")
    if allowed_exts is not None and suffix not in allowed_exts:
        raise WorkspaceError(
            f"不支持写入 {suffix or '无扩展名'} 文件；文本请使用 txt/md/csv/json/html 等格式，"
            "Word/Excel/PPT 请分别使用 create_docx/create_xlsx/create_pptx"
        )
    _assert_no_reparse(ws, target)
    return ws, target


def write_file(workspace: Path | str, relative_path: str, content: str, *, append: bool = False) -> dict[str, Any]:
    if not isinstance(content, str):
        raise WorkspaceError("文件内容必须是文本")
    ws, target = _prepare_write_target(workspace, relative_path, _TEXT_EXTENSIONS, _BLOCKED_WRITE_EXTENSIONS)
    try:
        if append and target.exists():
            existing = target.read_bytes()
            if len(existing) + len(content.encode("utf-8")) > MAX_TEXT_WRITE_BYTES:
                raise WorkspaceError("文件超过 5MB 写入上限")
            data = existing + content.encode("utf-8")
        else:
            data = content.encode("utf-8")
            if len(data) > MAX_TEXT_WRITE_BYTES:
                raise WorkspaceError("文件超过 5MB 写入上限")
        _atomic_write_bytes(target, data)
    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError(f"写入文件失败：{exc}") from exc
    return {"path": _rel_posix(target, ws), "size": len(data), "action": "appended" if append else "written"}


def replace_in_file(workspace: Path | str, relative_path: str, old_text: str, new_text: str, *, count: int = 0) -> dict[str, Any]:
    ws = _require_workspace(workspace)
    target = resolve_in_workspace(ws, relative_path)
    if not target.exists() or not target.is_file():
        raise WorkspaceError("文件不存在")
    if target.suffix.lower() not in _TEXT_EXTENSIONS and target.suffix.lower() != "":
        raise WorkspaceError("只支持在文本文件中替换内容；Word/Excel/PPT 请重新生成")
    if not isinstance(old_text, str) or not old_text:
        raise WorkspaceError("要查找的文本不能为空")
    if not isinstance(new_text, str):
        raise WorkspaceError("替换文本必须是字符串")
    text = _read_text_raw(target, max_bytes=MAX_TEXT_WRITE_BYTES)
    occurrences = text.count(old_text)
    if occurrences == 0:
        raise WorkspaceError("文件中没有找到要替换的文本")
    limit = occurrences if int(count or 0) <= 0 else int(count)
    replaced = text.replace(old_text, new_text, limit)
    data = replaced.encode("utf-8")
    if len(data) > MAX_TEXT_WRITE_BYTES:
        raise WorkspaceError("替换后的文件超过 5MB 上限")
    _assert_no_reparse(ws, target)
    _atomic_write_bytes(target, data)
    return {"path": _rel_posix(target, ws), "replaced": min(limit, occurrences), "occurrences": occurrences}


def delete_file(workspace: Path | str, relative_path: str) -> dict[str, Any]:
    ws = _require_workspace(workspace)
    target = resolve_in_workspace(ws, relative_path)
    if target == ws:
        raise WorkspaceError("不能删除工作区根目录")
    if not target.exists():
        raise WorkspaceError("文件不存在")
    if target.is_dir():
        raise WorkspaceError("不支持删除文件夹，请只删除文件")
    if _is_reparse(target):
        raise WorkspaceError("目标文件是链接/快捷方式，已拒绝删除")
    rel = _rel_posix(target, ws)
    try:
        target.unlink()
    except OSError as exc:
        raise WorkspaceError(f"删除文件失败：{exc}") from exc
    return {"path": rel, "deleted": True}


# --------------------------------------------------------------------------- office docs
def _docx_font(style, east_asia: str = "Microsoft YaHei", latin: str = "Calibri", size: float | None = None) -> None:
    try:
        style.font.name = latin
        if size:
            style.font.size = size
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rFonts")
        if rfonts is None:
            from docx.oxml.ns import qn
            rfonts = rpr.get_or_add_rFonts()
        from docx.oxml.ns import qn
        rfonts.set(qn("w:eastAsia"), east_asia)
    except Exception:
        pass


def create_docx(workspace: Path | str, relative_path: str, title: str, content: str) -> dict[str, Any]:
    try:
        from docx import Document
        from docx.shared import Pt, RGBColor
        from docx.enum.text import WD_ALIGN_PARAGRAPH
    except Exception as exc:  # pragma: no cover
        raise WorkspaceError("当前环境缺少 Word 生成组件（python-docx）") from exc
    ws, target = _prepare_write_target(workspace, relative_path, {".docx"}, None)
    title = str(title or "").strip() or "文档"
    content = str(content or "")
    if len(content) > MAX_DOCX_CHARS:
        raise WorkspaceError(f"文档内容过长（超过 {MAX_DOCX_CHARS} 字）")
    try:
        doc = Document()
        _docx_font(doc.styles["Normal"], size=Pt(11))
        for style_name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
            try:
                _docx_font(doc.styles[style_name])
            except Exception:
                pass
        head = doc.add_heading(title, level=0)
        head.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for raw_line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = raw_line.rstrip()
            stripped = line.strip()
            if not stripped:
                try:
                    doc.add_paragraph("")
                except Exception:
                    pass
                continue
            if stripped.startswith("### "):
                doc.add_heading(stripped[4:].strip(), level=3)
            elif stripped.startswith("## "):
                doc.add_heading(stripped[3:].strip(), level=2)
            elif stripped.startswith("# "):
                doc.add_heading(stripped[2:].strip(), level=1)
            elif re.match(r"^[-*•]\s+", stripped):
                doc.add_paragraph(re.sub(r"^[-*•]\s+", "", stripped), style="List Bullet")
            elif re.match(r"^\d+[.、)]\s+", stripped):
                doc.add_paragraph(re.sub(r"^\d+[.、)]\s+", "", stripped), style="List Number")
            elif stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
                cells = [c.strip() for c in stripped.strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
                    continue
                # Simple one-row table per markdown row is awkward; add as a table only
                # when consecutive rows are detected below.  Here fall back to text.
                doc.add_paragraph(" | ".join(cells))
            else:
                doc.add_paragraph(stripped)
        props = doc.core_properties
        props.title = title
        props.author = "WeChatBot"
        props.comments = f"Generated by DeepSeek in workspace {ws.name}"
        from io import BytesIO
        buf = BytesIO()
        doc.save(buf)
        data = buf.getvalue()
        _atomic_write_bytes(target, data)
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"生成 Word 文档失败：{exc}") from exc
    return {"path": _rel_posix(target, ws), "size": len(data), "format": "docx"}


def _cell_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple, dict)):
        import json
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def create_xlsx(workspace: Path | str, relative_path: str, sheets: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except Exception as exc:  # pragma: no cover
        raise WorkspaceError("当前环境缺少 Excel 生成组件（openpyxl）") from exc
    ws, target = _prepare_write_target(workspace, relative_path, {".xlsx"}, None)
    if not isinstance(sheets, list) or not sheets:
        raise WorkspaceError("sheets 必须是非空数组，每项包含 name 与 rows")
    if len(sheets) > MAX_XLSX_SHEETS:
        raise WorkspaceError(f"工作表数量过多（最多 {MAX_XLSX_SHEETS} 个）")
    try:
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        used_names: set[str] = set()
        for idx, sheet in enumerate(sheets, 1):
            if not isinstance(sheet, dict):
                raise WorkspaceError("每个工作表必须是对象：{name, rows}")
            name = sanitize_component(str(sheet.get("name") or f"Sheet{idx}"), max_len=28, fallback=f"Sheet{idx}")
            name = re.sub(r"[\[\]:*?/\\]", "_", name)[:31] or f"Sheet{idx}"
            base_name = name
            n = 2
            while name.lower() in used_names:
                name = f"{base_name[:28]}_{n}"
                n += 1
            used_names.add(name.lower())
            rows = sheet.get("rows")
            if not isinstance(rows, list) or not rows:
                raise WorkspaceError(f"工作表「{name}」的 rows 必须是非空二维数组")
            if len(rows) > MAX_XLSX_ROWS:
                raise WorkspaceError(f"工作表「{name}」行数超过 {MAX_XLSX_ROWS}")
            col_count = max(len(r) if isinstance(r, (list, tuple)) else 1 for r in rows)
            if col_count > MAX_XLSX_COLS:
                raise WorkspaceError(f"工作表「{name}」列数超过 {MAX_XLSX_COLS}")
            sh = wb.create_sheet(name)
            widths = [8] * col_count
            header_font = Font(bold=True, color="FFFFFF")
            header_fill = PatternFill("solid", fgColor="1F1F1F")
            thin = Side(style="thin", color="D9D9D9")
            border = Border(left=thin, right=thin, top=thin, bottom=thin)
            for r_idx, row in enumerate(rows, 1):
                vals = list(row) if isinstance(row, (list, tuple)) else [row]
                for c_idx in range(1, col_count + 1):
                    value = vals[c_idx - 1] if c_idx - 1 < len(vals) else None
                    cell = sh.cell(row=r_idx, column=c_idx, value=_cell_value(value))
                    cell.border = border
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                    if r_idx == 1:
                        cell.font = header_font
                        cell.fill = header_fill
                    text = "" if value is None else str(value)
                    est = sum(2 if ord(ch) > 127 else 1 for ch in text)
                    widths[c_idx - 1] = max(widths[c_idx - 1], min(45, est + 2))
            for c_idx, width in enumerate(widths, 1):
                sh.column_dimensions[get_column_letter(c_idx)].width = width
            sh.freeze_panes = "A2"
            if len(rows) > 1:
                sh.auto_filter.ref = f"A1:{get_column_letter(col_count)}{min(len(rows), MAX_XLSX_ROWS)}"
        from io import BytesIO
        buf = BytesIO()
        wb.save(buf)
        data = buf.getvalue()
        _atomic_write_bytes(target, data)
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"生成 Excel 失败：{exc}") from exc
    return {"path": _rel_posix(target, ws), "size": len(data), "format": "xlsx"}


def create_pptx(workspace: Path | str, relative_path: str, title: str, slides: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except Exception as exc:  # pragma: no cover
        raise WorkspaceError("当前环境缺少 PowerPoint 生成组件（python-pptx）") from exc
    ws, target = _prepare_write_target(workspace, relative_path, {".pptx"}, None)
    title = str(title or "").strip() or "演示文稿"
    if not isinstance(slides, list) or not slides:
        raise WorkspaceError("slides 必须是非空数组，每项包含 title 与 bullets")
    if len(slides) > MAX_PPTX_SLIDES:
        raise WorkspaceError(f"幻灯片数量过多（最多 {MAX_PPTX_SLIDES} 页）")
    try:
        prs = Presentation()
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)
        # Title slide
        title_slide = prs.slides.add_slide(prs.slide_layouts[0])
        title_slide.shapes.title.text = title
        if len(title_slide.placeholders) > 1:
            title_slide.placeholders[1].text = "由 DeepSeek 生成 · WeChatBot 工作区"
        for idx, slide_data in enumerate(slides, 1):
            if not isinstance(slide_data, dict):
                raise WorkspaceError("每页幻灯片必须是对象：{title, bullets}")
            slide_title = str(slide_data.get("title") or f"第 {idx} 部分").strip()
            bullets = slide_data.get("bullets") or []
            if isinstance(bullets, str):
                bullets = [b for b in bullets.split("\n") if b.strip()]
            if not isinstance(bullets, list):
                raise WorkspaceError("bullets 必须是字符串数组")
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = slide_title
            body = slide.placeholders[1].text_frame
            body.clear()
            bullets = [str(b).strip() for b in bullets if str(b).strip()][:12]
            if not bullets:
                bullets = [""]
            for i, bullet in enumerate(bullets):
                para = body.paragraphs[0] if i == 0 else body.add_paragraph()
                para.text = bullet
                para.level = 0
                for run in para.runs:
                    run.font.size = Pt(22)
            notes = str(slide_data.get("notes") or "").strip()
            if notes:
                try:
                    slide.notes_slide.notes_text_frame.text = notes[:4000]
                except Exception:
                    pass
        prs.core_properties.title = title
        prs.core_properties.author = "WeChatBot"
        from io import BytesIO
        buf = BytesIO()
        prs.save(buf)
        data = buf.getvalue()
        _atomic_write_bytes(target, data)
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"生成 PowerPoint 失败：{exc}") from exc
    return {"path": _rel_posix(target, ws), "size": len(data), "format": "pptx"}


def create_zip(workspace: Path | str, relative_path: str, items: list[str]) -> dict[str, Any]:
    ws, target = _prepare_write_target(workspace, relative_path, {".zip"}, None)
    if not isinstance(items, list) or not items:
        raise WorkspaceError("items 必须是非空数组（要打包的工作区文件/文件夹相对路径）")
    files: list[Path] = []
    for item in items:
        p = resolve_in_workspace(ws, str(item))
        if not p.exists():
            raise WorkspaceError(f"要打包的路径不存在：{item}")
        if p.is_dir():
            for root, dirs, names in os.walk(p):
                dirs[:] = [d for d in dirs if not _is_reparse(Path(root) / d)]
                for name in names:
                    fp = Path(root) / name
                    if _is_reparse(fp) or fp.resolve() == target.resolve():
                        continue
                    files.append(fp)
        else:
            if p.resolve() != target.resolve():
                files.append(p)
    files = sorted(set(files))
    if not files:
        raise WorkspaceError("没有可打包的文件")
    if len(files) > MAX_ZIP_FILES:
        raise WorkspaceError(f"打包文件过多（最多 {MAX_ZIP_FILES} 个）")
    total = 0
    for f in files:
        try:
            total += f.stat().st_size
        except OSError:
            pass
    if total > MAX_ZIP_BYTES:
        raise WorkspaceError(f"打包内容过大（超过 {MAX_ZIP_BYTES // (1024*1024)}MB）")
    try:
        from io import BytesIO
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for f in files:
                if _is_reparse(f):
                    continue
                arcname = f.resolve().relative_to(ws).as_posix()
                zf.write(f, arcname)
        data = buf.getvalue()
        if len(data) > MAX_ZIP_BYTES:
            raise WorkspaceError("压缩包超过大小上限")
        _atomic_write_bytes(target, data)
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"生成压缩包失败：{exc}") from exc
    return {"path": _rel_posix(target, ws), "size": len(data), "files": len(files), "format": "zip"}


# --------------------------------------------------------------------------- sending
def validate_send_file(workspace: Path | str, relative_path: str, *, max_bytes: int = MAX_SEND_BYTES) -> dict[str, Any]:
    ws = _require_workspace(workspace)
    target = resolve_in_workspace(ws, relative_path)
    if not target.exists():
        raise WorkspaceError(f"要发送的文件不存在：{relative_path}")
    if not target.is_file():
        raise WorkspaceError("只能发送文件，不能发送文件夹")
    if _is_reparse(target):
        raise WorkspaceError("目标文件是链接/快捷方式，已拒绝发送")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise WorkspaceError(f"读取文件信息失败：{exc}") from exc
    if size <= 0:
        raise WorkspaceError("不能发送空文件")
    if size > max_bytes:
        raise WorkspaceError(f"文件过大（{size / 1024 / 1024:.1f}MB），单文件上限为 {max_bytes // (1024 * 1024)}MB")
    return {"path": _rel_posix(target, ws), "abs_path": str(target), "name": target.name, "size": size}


def list_all_files(workspace: Path | str, *, limit: int = 100) -> list[dict[str, Any]]:
    """Recursive file list (excluding directories) for UI dialogs."""
    ws = _require_workspace(workspace)
    rows: list[dict[str, Any]] = []
    for root, dirs, names in os.walk(ws):
        dirs[:] = sorted(d for d in dirs if not _is_reparse(Path(root) / d))
        for name in sorted(names):
            p = Path(root) / name
            if _is_reparse(p):
                continue
            try:
                rows.append(_file_row(p, ws))
            except Exception:
                continue
            if len(rows) >= limit:
                return rows
    return rows


def open_in_explorer(path: Path | str | None = None) -> bool:
    """Open a workspace folder in Windows Explorer (no shell execution)."""
    target = Path(path) if path else workspace_root()
    try:
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))  # type: ignore[attr-defined]
        return True
    except Exception:
        return False


def open_file(path: Path | str) -> bool:
    target = Path(path)
    try:
        if not target.exists() or not target.is_file():
            return False
        os.startfile(str(target))  # type: ignore[attr-defined]
        return True
    except Exception:
        return False

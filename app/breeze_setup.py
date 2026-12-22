# -*- coding: utf-8 -*-
"""Breeze TTS 2 运行环境一键下载与部署（4.9.3）。

本地没有 Breeze TTS 2（breeze-server.exe / libbreeze.dll / 模型 GGUF）时，设置页
「Breeze TTS 2 运行环境」面板可以一键下载并部署：

  1. 运行程序：HoppouAI/Breeze-TTS-2.cpp 的 Windows x64 Vulkan 发布包（zip）
  2. 模型：breeze-tts-2-q8_0.gguf（优先魔搭 ModelScope 镜像，其次 hf-mirror / Hugging Face）

下载全程支持多源回退、断点续传（.part 保留，取消或断网后下次接着下）与 SHA-256 校验；
运行程序解压到 breeze\\ 根目录，模型放到 breeze\\models\\，完成后即可在设置页试听 /
新建自定义音色。
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import time
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("breeze_setup")

# --------------------------------------------------------------------------
# 下载源（固定版本 + SHA-256；内容校验通过才落盘）
# --------------------------------------------------------------------------
RUNTIME_VERSION = "v0.1.7"
RUNTIME_ZIP_NAME = "breeze-tts-2-v0.1.7-windows-x64-vulkan.zip"
RUNTIME_SIZE = 72_930_161
RUNTIME_SHA256 = "63fb117e5c6b04e33ac513d6ca80c621d01bdbdebcf7a8486f872d181ae3c88f"
_RUNTIME_GH = f"https://github.com/HoppouAI/Breeze-TTS-2.cpp/releases/download/{RUNTIME_VERSION}/{RUNTIME_ZIP_NAME}"
# 国内直连 GitHub 经常超时：优先走公开加速镜像，直连兜底；全部内容做 SHA-256 校验。
RUNTIME_URLS = (
    f"https://gh-proxy.org/{_RUNTIME_GH}",
    f"https://v6.gh-proxy.com/{_RUNTIME_GH}",
    _RUNTIME_GH,
    f"https://ghproxy.net/{_RUNTIME_GH}",
)

MODEL_NAME = "breeze-tts-2-q8_0.gguf"
MODEL_SIZE = 3_568_844_480
MODEL_SHA256 = "a02bcc4b69b0601032727f8040c4942149b1b73aa0f69022fe5aaa6a8f0ef879"
MODEL_URLS = (
    # 魔搭社区镜像（与 Hugging Face 官方仓库同一文件、同一 SHA-256）
    "https://www.modelscope.cn/models/tardigrade4ai/Breeze-TTS-2.cpp/resolve/master/breeze-tts-2-q8_0.gguf",
    "https://hf-mirror.com/HoppouAI/Breeze-TTS-2.cpp/resolve/main/breeze-tts-2-q8_0.gguf",
    "https://huggingface.co/HoppouAI/Breeze-TTS-2.cpp/resolve/main/breeze-tts-2-q8_0.gguf",
)

# 运行程序压缩包解压后必须存在的文件
RUNTIME_FILES = ("breeze-server.exe", "libbreeze.dll")
RUNTIME_EXTRACT_RESERVE = 600 * 1024 * 1024  # 解压运行程序 + 临时文件余量
MODEL_RESERVE = 64 * 1024 * 1024

_CONNECT_TIMEOUT = 10
_READ_TIMEOUT = 20
_CHUNK = 128 * 1024
_RETRIES_PER_URL = 3
_RETRY_BACKOFF = 1.5
_HASH_CHUNK = 4 * 1024 * 1024


@dataclass(frozen=True)
class DownloadSpec:
    phase: str
    title: str
    filename: str
    urls: tuple[str, ...]
    size: int = 0
    sha256: str = ""


RUNTIME_SPEC = DownloadSpec(
    phase="runtime",
    title="Breeze TTS 2 运行程序",
    filename=RUNTIME_ZIP_NAME,
    urls=RUNTIME_URLS,
    size=RUNTIME_SIZE,
    sha256=RUNTIME_SHA256,
)
MODEL_SPEC = DownloadSpec(
    phase="model",
    title="Breeze TTS 2 模型",
    filename=MODEL_NAME,
    urls=MODEL_URLS,
    size=MODEL_SIZE,
    sha256=MODEL_SHA256,
)


class BreezeSetupError(RuntimeError):
    """下载 / 解压 / 校验 Breeze TTS 2 运行环境失败。"""


class _Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# 格式化 / 路径工具
# --------------------------------------------------------------------------
def format_size(num: Any) -> str:
    try:
        n = float(num)
    except Exception:
        n = 0.0
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{int(max(0.0, n))} B"


def format_duration(seconds: Any) -> str:
    try:
        s = int(round(float(seconds)))
    except Exception:
        return "未知"
    if s < 0:
        return "未知"
    if s < 60:
        return f"{s} 秒"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {sec:02d} 秒"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m:02d} 分"


def resolve_root(root: Any = None) -> Path:
    """运行环境目录：默认与 Breeze 服务一致（数据目录 breeze\\）。"""
    if root is not None and str(root).strip():
        return Path(root)
    from app import voice

    return voice.breeze_dir()


def _find_model(root: Path, filename: str = MODEL_NAME) -> Optional[Path]:
    models = root / "models"
    if not models.is_dir():
        return None
    exact = models / filename
    if exact.is_file():
        return exact
    for pattern in ("breeze-tts-2*.gguf", "*.gguf"):
        hits = sorted(p for p in models.glob(pattern) if p.is_file() and not p.name.endswith(".part"))
        if hits:
            return hits[0]
    return None


def _part_paths(root: Path, runtime_spec: DownloadSpec, model_spec: DownloadSpec) -> dict[str, Path]:
    return {
        "runtime": root / ".download" / (runtime_spec.filename + ".part"),
        "model": root / "models" / (model_spec.filename + ".part"),
    }


def _free_bytes(path: Path) -> int:
    target = path
    try:
        while not target.exists() and target != target.parent:
            target = target.parent
        return int(shutil.disk_usage(str(target)).free)
    except Exception:
        return 0


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _cleanup_download_dir(root: Path) -> None:
    d = root / ".download"
    try:
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    except OSError:
        pass


def _emit(progress: Optional[Callable[[dict[str, Any]], None]], **info: Any) -> None:
    if progress is None:
        return
    try:
        progress(dict(info))
    except Exception:
        pass


# --------------------------------------------------------------------------
# 状态检测
# --------------------------------------------------------------------------
def breeze_install_status(
    root: Any = None,
    *,
    runtime_spec: Optional[DownloadSpec] = None,
    model_spec: Optional[DownloadSpec] = None,
) -> dict[str, Any]:
    """检测本地 Breeze TTS 2 运行环境（只看文件是否存在，很快）。"""
    runtime_spec = runtime_spec or RUNTIME_SPEC
    model_spec = model_spec or MODEL_SPEC
    base = resolve_root(root)
    runtime_missing = [name for name in RUNTIME_FILES if not (base / name).is_file()]
    runtime_ok = not runtime_missing
    model = _find_model(base, model_spec.filename)
    model_ok = model is not None
    missing: list[str] = []
    labels: list[str] = []
    if not runtime_ok:
        missing.append("runtime")
        labels.append("运行程序（" + "、".join(runtime_missing) + "）")
    if not model_ok:
        missing.append("model")
        labels.append("模型（" + model_spec.filename + "）")

    parts = _part_paths(base, runtime_spec, model_spec)
    partial = 0
    needed = 0
    if not runtime_ok:
        have = _size_of(parts["runtime"])
        partial += have
        needed += max(0, int(runtime_spec.size or 0) - have) if runtime_spec.size else 0
    if not model_ok:
        have = _size_of(parts["model"])
        partial += have
        needed += max(0, int(model_spec.size or 0) - have) if model_spec.size else 0
    reserve = (RUNTIME_EXTRACT_RESERVE if not runtime_ok else 0) + (MODEL_RESERVE if not model_ok else 0)
    free = _free_bytes(base)
    return {
        "installed": not missing,
        "runtime_ok": runtime_ok,
        "model_ok": model_ok,
        "missing": missing,
        "missing_runtime_files": runtime_missing,
        "missing_labels": labels,
        "dir": str(base),
        "model": str(model) if model is not None else "",
        "model_name": model.name if model is not None else model_spec.filename,
        "has_partial": partial > 0,
        "partial_bytes": partial,
        "download_bytes": needed,
        "need_bytes": needed + reserve,
        "free_bytes": free,
        "enough_space": (free <= 0) or (free >= needed + reserve),
        "runtime_size": int(runtime_spec.size or 0),
        "model_size": int(model_spec.size or 0),
        "runtime_version": RUNTIME_VERSION,
    }


# --------------------------------------------------------------------------
# 下载（多源 + 断点续传 + SHA-256）
# --------------------------------------------------------------------------
def _host(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).hostname or url
    except Exception:
        return url


def _sha256_file(path: Path, on_progress=None, cancel: Optional[threading.Event] = None) -> str:
    h = hashlib.sha256()
    read = 0
    last = 0.0
    with open(path, "rb") as fh:
        while True:
            if cancel is not None and cancel.is_set():
                raise _Cancelled()
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
            read += len(chunk)
            if on_progress is not None:
                now = time.time()
                if now - last >= 0.2:
                    last = now
                    on_progress(read)
    if on_progress is not None:
        on_progress(read)
    return h.hexdigest()


def _download_from_url(
    spec: DownloadSpec,
    url: str,
    part: Path,
    *,
    progress: Optional[Callable[[dict[str, Any]], None]],
    cancel: threading.Event,
    overall_base: int,
    overall_total: int,
) -> bool:
    """从单个源下载到 part（支持断点续传与重试），完成且校验通过返回 True。"""
    import requests

    host = _host(url)
    expected = int(spec.size or 0)

    def emit(**kw: Any) -> None:
        _emit(progress, phase=spec.phase, source=host, **kw)

    for attempt in range(1, _RETRIES_PER_URL + 1):
        if cancel.is_set():
            raise _Cancelled()
        have = _size_of(part)
        if expected and have > expected:
            try:
                part.unlink()
            except OSError:
                pass
            have = 0
        if expected and have >= expected:
            break  # 上次已经下完，直接进入校验
        headers = {"User-Agent": "WeChatBot-Desktop"}
        if have > 0:
            headers["Range"] = f"bytes={have}-"
        try:
            resp = requests.get(
                url,
                stream=True,
                headers=headers,
                timeout=(_CONNECT_TIMEOUT, _READ_TIMEOUT),
                allow_redirects=True,
            )
        except Exception as exc:
            log.info("连接 %s 失败（第 %s 次）: %s", host, attempt, exc)
            emit(
                status="retrying",
                done=have,
                total=expected,
                overall_done=overall_base + have,
                overall_total=overall_total,
                note=f"连接 {host} 失败，正在重试（{attempt}/{_RETRIES_PER_URL}）…",
            )
            if attempt < _RETRIES_PER_URL:
                time.sleep(_RETRY_BACKOFF * attempt)
            continue
        try:
            if resp.status_code == 416 and have > 0:
                # 服务端认为范围无效：本地 .part 可能已完整或不可用
                if expected and have == expected:
                    break
                try:
                    part.unlink()
                except OSError:
                    pass
                continue
            if resp.status_code == 206:
                if have > 0:
                    mode = "ab"
                    got = have
                else:
                    mode = "wb"
                    got = 0
            elif resp.status_code == 200:
                mode = "wb"
                got = 0
            else:
                log.info("%s 返回 HTTP %s", host, resp.status_code)
                emit(
                    status="retrying",
                    done=have,
                    total=expected,
                    overall_done=overall_base + have,
                    overall_total=overall_total,
                    note=f"下载源 {host} 返回 HTTP {resp.status_code}，正在尝试下一个下载源…",
                )
                break  # 换下一个源
            t0 = time.time()
            start_bytes = got
            last_emit = 0.0
            emit(
                status="downloading",
                done=got,
                total=expected,
                overall_done=overall_base + got,
                overall_total=overall_total,
                speed=0.0,
            )
            try:
                with open(part, mode) as fh:
                    for chunk in resp.iter_content(_CHUNK):
                        if cancel.is_set():
                            raise _Cancelled()
                        if not chunk:
                            continue
                        fh.write(chunk)
                        got += len(chunk)
                        now = time.time()
                        if now - last_emit >= 0.25:
                            last_emit = now
                            speed = (got - start_bytes) / max(1e-6, now - t0)
                            emit(
                                status="downloading",
                                done=got,
                                total=expected,
                                overall_done=overall_base + got,
                                overall_total=overall_total,
                                speed=speed,
                            )
            finally:
                resp.close()
        except _Cancelled:
            raise
        except Exception as exc:
            # 流中断：.part 保留，下一次重试 / 下一个源按 Range 续传
            size_now = _size_of(part)
            log.info("下载 %s 中断（%s，第 %s 次）: %s", spec.title, host, attempt, exc)
            emit(
                status="retrying",
                done=size_now,
                total=expected,
                overall_done=overall_base + size_now,
                overall_total=overall_total,
                note=f"下载中断（{format_size(size_now)} / {format_size(expected)}），正在断点续传…",
            )
            if attempt < _RETRIES_PER_URL:
                time.sleep(_RETRY_BACKOFF * attempt)
            continue
        size_now = _size_of(part)
        if expected and size_now < expected:
            log.info("下载 %s 未完成（%s / %s）", spec.title, size_now, expected)
            emit(
                status="retrying",
                done=size_now,
                total=expected,
                overall_done=overall_base + size_now,
                overall_total=overall_total,
                note=f"连接中断（{format_size(size_now)} / {format_size(expected)}），正在断点续传…",
            )
            if attempt < _RETRIES_PER_URL:
                time.sleep(_RETRY_BACKOFF * attempt)
            continue
        break

    final_size = _size_of(part)
    if expected and final_size != expected:
        return False
    if spec.sha256:
        emit(
            status="verifying",
            done=0,
            total=final_size,
            overall_done=overall_base,
            overall_total=overall_total,
            note="",
        )
        try:
            digest = _sha256_file(
                part,
                on_progress=lambda n: emit(
                    status="verifying",
                    done=n,
                    total=final_size,
                    overall_done=overall_base + n,
                    overall_total=overall_total,
                ),
                cancel=cancel,
            )
        except _Cancelled:
            raise
        if digest.lower() != spec.sha256.lower():
            log.warning("%s SHA-256 校验失败（%s）", spec.title, host)
            try:
                part.unlink()
            except OSError:
                pass
            emit(
                status="retrying",
                done=0,
                total=expected,
                overall_done=overall_base,
                overall_total=overall_total,
                note=f"下载源 {host} 的文件校验失败，正在尝试下一个下载源…",
            )
            return False
    return True


def _download_spec(
    spec: DownloadSpec,
    dest: Path,
    part: Path,
    *,
    progress: Optional[Callable[[dict[str, Any]], None]],
    cancel: threading.Event,
    overall_base: int,
    overall_total: int,
) -> None:
    part.parent.mkdir(parents=True, exist_ok=True)
    if not spec.urls:
        raise BreezeSetupError(f"{spec.title}没有可用的下载地址")
    tried: list[str] = []
    for url in spec.urls:
        if cancel.is_set():
            raise _Cancelled()
        tried.append(_host(url))
        ok = _download_from_url(
            spec,
            url,
            part,
            progress=progress,
            cancel=cancel,
            overall_base=overall_base,
            overall_total=overall_total,
        )
        if ok:
            try:
                if dest.exists():
                    dest.unlink()
                os.replace(part, dest)
            except OSError:
                shutil.move(str(part), str(dest))
            return
    raise BreezeSetupError(
        f"下载 {spec.title} 失败：所有下载源都不可用或校验失败（{'、'.join(tried[-4:])}）。请检查网络后重试，已下载的部分会保留并断点续传。"
    )


# --------------------------------------------------------------------------
# 解压运行程序
# --------------------------------------------------------------------------
def _extract_runtime(zip_path: Path, root: Path) -> list[str]:
    """把运行程序 zip 解压到 root（去掉压缩包里的顶层目录），返回写出的文件列表。"""
    try:
        zf = zipfile.ZipFile(zip_path)
    except Exception as exc:
        raise BreezeSetupError(f"运行程序压缩包无法打开：{exc}") from exc
    written: list[str] = []
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        names = [i.filename.replace("\\", "/") for i in infos]
        exe_idx = next((k for k, n in enumerate(names) if n.rsplit("/", 1)[-1].lower() == "breeze-server.exe"), None)
        if exe_idx is None:
            raise BreezeSetupError("运行程序压缩包里没有找到 breeze-server.exe")
        exe_name = names[exe_idx]
        prefix = exe_name.rsplit("/", 1)[0] + "/" if "/" in exe_name else ""
        root_resolved = root.resolve()
        for info, name in zip(infos, names):
            if prefix and not name.startswith(prefix):
                continue
            rel = name[len(prefix):] if prefix else name
            parts = [p for p in rel.split("/") if p not in ("", ".")]
            if not parts or any(p == ".." or ":" in p for p in parts):
                continue
            target = root_resolved.joinpath(*parts)
            try:
                target.relative_to(root_resolved)
            except ValueError:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            written.append(str(target))
    return written


# --------------------------------------------------------------------------
# 一键下载并部署
# --------------------------------------------------------------------------
def install_breeze_tts(
    progress: Optional[Callable[[dict[str, Any]], None]] = None,
    cancel: Optional[threading.Event] = None,
    *,
    root: Any = None,
    runtime_spec: Optional[DownloadSpec] = None,
    model_spec: Optional[DownloadSpec] = None,
) -> dict[str, Any]:
    """下载并部署 Breeze TTS 2（运行程序 + 模型）到 breeze 目录。

    - 已存在（且完整）的部分自动跳过；
    - 取消或网络中断时保留 .part，下次调用从断点续传；
    - 返回 ``breeze_install_status()`` 的结果，并附带 ``cancelled`` 标记。
    """
    runtime_spec = runtime_spec or RUNTIME_SPEC
    model_spec = model_spec or MODEL_SPEC
    base = resolve_root(root)
    cancel = cancel or threading.Event()
    (base / "models").mkdir(parents=True, exist_ok=True)
    (base / "voices").mkdir(parents=True, exist_ok=True)

    status = breeze_install_status(base, runtime_spec=runtime_spec, model_spec=model_spec)
    need_runtime = not status["runtime_ok"]
    need_model = not status["model_ok"]
    if status["free_bytes"] > 0 and not status["enough_space"]:
        raise BreezeSetupError(
            f"磁盘剩余空间不足：还需要约 {format_size(status['need_bytes'])}，"
            f"当前磁盘只剩 {format_size(status['free_bytes'])}。请清理磁盘后重试。"
        )

    overall_total = 0
    if need_runtime:
        overall_total += int(runtime_spec.size or 0)
    if need_model:
        overall_total += int(model_spec.size or 0)
    overall_base = 0
    parts = _part_paths(base, runtime_spec, model_spec)

    try:
        if need_runtime:
            _emit(
                progress,
                phase="runtime",
                status="starting",
                done=0,
                total=int(runtime_spec.size or 0),
                overall_done=0,
                overall_total=overall_total,
            )
            zip_dest = base / ".download" / runtime_spec.filename
            _download_spec(
                runtime_spec,
                zip_dest,
                parts["runtime"],
                progress=progress,
                cancel=cancel,
                overall_base=overall_base,
                overall_total=overall_total,
            )
            _emit(
                progress,
                phase="runtime",
                status="extracting",
                done=0,
                total=int(runtime_spec.size or 0),
                overall_done=overall_base + int(runtime_spec.size or 0),
                overall_total=overall_total,
                note="正在解压运行程序…",
            )
            _extract_runtime(zip_dest, base)
            try:
                zip_dest.unlink()
            except OSError:
                pass
            _cleanup_download_dir(base)
            missing_after = [n for n in RUNTIME_FILES if not (base / n).is_file()]
            if missing_after:
                raise BreezeSetupError("运行程序解压后缺少关键文件：" + "、".join(missing_after))
            overall_base += int(runtime_spec.size or 0)

        if need_model:
            _emit(
                progress,
                phase="model",
                status="starting",
                done=0,
                total=int(model_spec.size or 0),
                overall_done=overall_base,
                overall_total=overall_total,
            )
            dest = base / "models" / model_spec.filename
            _download_spec(
                model_spec,
                dest,
                parts["model"],
                progress=progress,
                cancel=cancel,
                overall_base=overall_base,
                overall_total=overall_total,
            )
            overall_base += int(model_spec.size or 0)
    except _Cancelled:
        st = breeze_install_status(base, runtime_spec=runtime_spec, model_spec=model_spec)
        st["cancelled"] = True
        _emit(progress, phase="", status="cancelled", overall_done=0, overall_total=overall_total, note="已取消下载")
        return st

    _cleanup_download_dir(base)
    result = breeze_install_status(base, runtime_spec=runtime_spec, model_spec=model_spec)
    result["cancelled"] = False
    _emit(progress, phase="done", status="done", overall_done=overall_total, overall_total=overall_total, note="")
    return result
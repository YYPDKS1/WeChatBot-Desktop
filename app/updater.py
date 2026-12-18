# -*- coding: utf-8 -*-
"""Auto-update detection for WeChatBot Desktop (4.7.0).

Checks the latest public GitHub Release of YYPDKS1/WeChatBot-Desktop, compares
its version with APP_VERSION, and records the result in ``update_state.json``.
It never downloads or runs an installer by itself: the UI only opens the
release/asset page in the user's browser after explicit confirmation.

Network failures, rate limits and malformed responses are reported as a normal
``status='error'`` result (never raised to callers that record state).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

from app import paths
from app.config_store import load_config

UPDATE_REPO = "YYPDKS1/WeChatBot-Desktop"
UPDATE_API_URL = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
UPDATE_RELEASES_URL = f"https://github.com/{UPDATE_REPO}/releases"
UPDATE_LATEST_URL = f"{UPDATE_RELEASES_URL}/latest"
STATE_FILENAME = "update_state.json"
STATE_VERSION = 1
USER_AGENT = "WeChatBot-Desktop-Updater"
DEFAULT_TIMEOUT = 8
DEFAULT_INTERVAL_HOURS = 24
MAX_INTERVAL_HOURS = 168
MAX_NOTES_CHARS = 4000

_STATUS_VALUES = ("", "update_available", "up_to_date", "error")
_PROCESS_LOCK = threading.RLock()
_VERSION_RE = re.compile(r"\d+(?:\.\d+){0,3}")


class UpdateError(RuntimeError):
    """A friendly update-check failure."""


def _state_path(path: Path | str | None = None) -> Path:
    return Path(path) if path else paths.data_dir() / STATE_FILENAME


def _read_json(path: Path) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except Exception:
                pass
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def default_update_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "last_check_at": 0,
        "last_status": "",
        "current_version": "",
        "latest_version": "",
        "release_name": "",
        "release_url": "",
        "asset_name": "",
        "asset_url": "",
        "asset_size": 0,
        "notes": "",
        "error": "",
        "ignored_version": "",
        "last_source": "",
    }


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def normalize_update_state(state: Any) -> dict[str, Any]:
    base = default_update_state()
    if not isinstance(state, dict):
        return base
    for key in base:
        if key in state:
            base[key] = state[key]
    base["version"] = STATE_VERSION
    base["last_check_at"] = max(0, _as_int(base.get("last_check_at"), 0))
    base["asset_size"] = max(0, _as_int(base.get("asset_size"), 0))
    status = str(base.get("last_status") or "").strip()
    base["last_status"] = status if status in _STATUS_VALUES else ""
    for key in ("current_version", "latest_version"):
        base[key] = normalize_version(base.get(key))
    for key in ("release_name", "release_url", "asset_name", "asset_url", "notes", "error",
                "ignored_version", "last_source"):
        base[key] = str(base.get(key) or "").strip()
    base["ignored_version"] = normalize_version(base.get("ignored_version"))
    return base


def load_update_state(path: Path | str | None = None) -> dict[str, Any]:
    """Load update_state.json; missing/corrupt files fall back to defaults."""
    target = _state_path(path)
    with _PROCESS_LOCK:
        data = _read_json(target)
    return normalize_update_state(data)


def save_update_state(state: dict[str, Any] | None, path: Path | str | None = None) -> dict[str, Any]:
    target = _state_path(path)
    normalized = normalize_update_state(state)
    with _PROCESS_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(target, normalized)
    return normalized


# --------------------------------------------------------------------------- versions
def normalize_version(value: Any) -> str:
    """Return a canonical dotted numeric version (e.g. 'v4.7.0' -> '4.7.0')."""
    raw = str(value or "").strip()
    match = _VERSION_RE.search(raw)
    if not match:
        return ""
    parts = [str(int(p)) for p in match.group(0).split(".")]
    return ".".join(parts)


def parse_version(value: Any) -> tuple[int, ...] | None:
    text = normalize_version(value)
    if not text:
        return None
    return tuple(int(p) for p in text.split("."))


def is_newer(latest: Any, current: Any) -> bool:
    """True when latest is a strictly newer dotted version than current."""
    a = parse_version(latest)
    b = parse_version(current)
    if a is None or b is None:
        return False
    width = max(len(a), len(b))
    aa = a + (0,) * (width - len(a))
    bb = b + (0,) * (width - len(b))
    return aa > bb


def _published_text(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw[:32]


# --------------------------------------------------------------------------- GitHub
def pick_asset(release: dict[str, Any] | None) -> dict[str, Any] | None:
    """Pick the Windows installer asset from a GitHub Release."""
    if not isinstance(release, dict):
        return None
    assets = [a for a in (release.get("assets") or []) if isinstance(a, dict)]
    if not assets:
        return None

    def score(a: dict[str, Any]) -> tuple[int, int]:
        name = str(a.get("name") or "").lower()
        url = str(a.get("browser_download_url") or "")
        if not url or not name.endswith(".exe"):
            return (-1, 0)
        if name.startswith("wechatbot_setup_") and "setup" in name:
            return (3, len(name))
        if "setup" in name:
            return (2, len(name))
        return (1, len(name))

    best = max(assets, key=score)
    if score(best)[0] <= 0:
        return None
    return {
        "name": str(best.get("name") or ""),
        "url": str(best.get("browser_download_url") or ""),
        "size": max(0, _as_int(best.get("size"), 0)),
    }


def fetch_latest_release_web(timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Fallback: discover the latest release from the public Releases web pages.

    Used when the unauthenticated GitHub API is rate-limited (HTTP 403).
    The HTML page is treated as external data only: we read the release tag,
    its install-asset link, and the published time; nothing is executed.
    """
    headers = {"User-Agent": f"Mozilla/5.0 ({USER_AGENT})"}
    latest_url = UPDATE_LATEST_URL
    try:
        resp = requests.get(latest_url, headers=headers, timeout=max(1.0, float(timeout)), allow_redirects=True)
    except requests.Timeout:
        raise UpdateError("连接 GitHub 超时，请检查网络后重试")
    except requests.RequestException as exc:
        raise UpdateError(f"无法连接 GitHub：{type(exc).__name__}")
    if resp.status_code == 404:
        raise UpdateError("更新仓库尚未发布任何版本")
    if resp.status_code != 200:
        raise UpdateError(f"GitHub 发布页返回 HTTP {resp.status_code}")
    text = str(getattr(resp, "text", "") or "")
    final_url = str(getattr(resp, "url", "") or latest_url)
    tag = ""
    match = re.search(r"/releases/tag/([^/?#\s]+)", final_url)
    if match:
        tag = urllib.parse.unquote(match.group(1))
    if not tag:
        tags = re.findall(r"/releases/tag/([A-Za-z0-9._+-]+)", text)
        if tags:
            tag = urllib.parse.unquote(tags[0])
    if not tag:
        raise UpdateError("无法从 GitHub 发布页解析最新版本")
    version = normalize_version(tag)
    if not version:
        raise UpdateError("无法解析最新版本号")
    html_url = f"{UPDATE_RELEASES_URL}/tag/{urllib.parse.quote(tag)}"
    published_at = ""
    time_match = re.search(r'<relative-time[^>]*datetime="([^"]+)"', text)
    if time_match:
        published_at = time_match.group(1)
    assets: list[dict[str, Any]] = []
    try:
        expanded = requests.get(
            f"{UPDATE_RELEASES_URL}/expanded_assets/{urllib.parse.quote(tag)}",
            headers=headers,
            timeout=max(1.0, float(timeout)),
            allow_redirects=True,
        )
        if expanded.status_code == 200:
            for href in re.findall(r'href="([^"]+\.exe[^"]*)"', str(getattr(expanded, "text", "") or "")):
                href = href.replace("&amp;", "&")
                if href.startswith("/"):
                    href = "https://github.com" + href
                if not href.startswith("https://"):
                    continue
                assets.append({
                    "name": urllib.parse.unquote(href.rsplit("/", 1)[-1]),
                    "browser_download_url": href,
                    "size": 0,
                })
    except Exception:
        assets = []
    if not assets:
        # Our installer asset naming is stable; keep the download button usable
        # even if the expanded-assets fragment is unavailable.
        assets.append({
            "name": f"WeChatBot_Setup_{version}.exe",
            "browser_download_url": f"{UPDATE_RELEASES_URL}/download/{urllib.parse.quote(tag)}/WeChatBot_Setup_{version}.exe",
            "size": 0,
        })
    return {
        "tag_name": tag,
        "name": f"WeChatBot Desktop {version}",
        "html_url": html_url,
        "body": "请前往发布页查看完整更新说明。",
        "published_at": published_at,
        "assets": assets,
    }


def fetch_latest_release(api_url: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    url = str(api_url or os.environ.get("WECHATBOT_UPDATE_API") or UPDATE_API_URL).strip()
    if not re.match(r"^https?://", url, re.I):
        raise UpdateError("更新地址无效")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
    try:
        resp = requests.get(url, headers=headers, timeout=max(1.0, float(timeout)))
    except requests.Timeout:
        raise UpdateError("连接 GitHub 超时，请检查网络后重试")
    except requests.RequestException as exc:
        raise UpdateError(f"无法连接 GitHub：{type(exc).__name__}")
    if resp.status_code == 403:
        hint = "GitHub API 频率限制" if "rate limit" in str(getattr(resp, "text", "")).lower() else "GitHub 拒绝访问"
        raise UpdateError(f"{hint}（HTTP 403），请稍后再试")
    if resp.status_code == 404:
        raise UpdateError("更新仓库尚未发布任何版本")
    if resp.status_code != 200:
        raise UpdateError(f"GitHub 返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception:
        raise UpdateError("GitHub 返回内容无法解析")
    if not isinstance(data, dict):
        raise UpdateError("GitHub 返回内容格式异常")
    return data


def _notes_text(release: dict[str, Any]) -> str:
    text = str(release.get("body") or "").strip()
    if len(text) > MAX_NOTES_CHARS:
        text = text[:MAX_NOTES_CHARS].rstrip() + "\n…"
    return text


def error_result(error: Any, current_version: Any = None) -> dict[str, Any]:
    current = normalize_version(current_version or paths.APP_VERSION)
    return {
        "status": "error",
        "current_version": current,
        "latest_version": "",
        "release_name": "",
        "release_url": "",
        "asset_name": "",
        "asset_url": "",
        "asset_size": 0,
        "notes": "",
        "error": str(error or "检查更新失败")[:300],
        "published_at": "",
        "checked_at": time.time(),
        "source": "github",
        "ignored_version": "",
    }


def check_for_update(
    current_version: Any = None,
    *,
    api_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    record: bool = True,
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Check GitHub for a newer release and (optionally) persist the result.

    Always returns a dict with status ``update_available`` / ``up_to_date`` /
    ``error``; network errors do not raise when ``record`` is managed here.
    """
    current = normalize_version(current_version or paths.APP_VERSION)
    checked_at = time.time()
    source = "github"
    try:
        try:
            release = fetch_latest_release(api_url=api_url, timeout=timeout)
        except Exception as api_error:
            # Use the public Releases HTML pages when the unauthenticated GitHub
            # API is unavailable or rate-limited. Custom/mock APIs never fall
            # back, so tests and fork feeds see exactly their endpoint.
            if api_url or os.environ.get("WECHATBOT_UPDATE_API"):
                raise
            try:
                release = fetch_latest_release_web(timeout=timeout)
                source = "github-web-fallback"
            except Exception:
                raise api_error
        latest = normalize_version(release.get("tag_name") or release.get("name") or "")
        if not latest:
            raise UpdateError("无法解析最新版本号")
        asset = pick_asset(release) or {}
        notes = _notes_text(release)
        status = "update_available" if is_newer(latest, current) else "up_to_date"
        result = {
            "status": status,
            "current_version": current,
            "latest_version": latest,
            "release_name": str(release.get("name") or release.get("tag_name") or "").strip(),
            "release_url": str(release.get("html_url") or UPDATE_RELEASES_URL).strip(),
            "asset_name": str(asset.get("name") or ""),
            "asset_url": str(asset.get("url") or ""),
            "asset_size": _as_int(asset.get("size"), 0),
            "notes": notes,
            "error": "",
            "published_at": _published_text(release.get("published_at")),
            "checked_at": checked_at,
            "source": source,
            "ignored_version": "",
        }
    except Exception as exc:
        msg = str(exc) if isinstance(exc, UpdateError) else f"{type(exc).__name__}: {exc}"
        result = error_result(msg[:240], current)
        result["checked_at"] = checked_at
    if record:
        try:
            old = load_update_state(path)
            merged = dict(old)
            merged.update({
                "last_check_at": int(result.get("checked_at") or checked_at),
                "last_status": result.get("status") or "",
                "current_version": result.get("current_version") or current,
                "latest_version": result.get("latest_version") or "",
                "release_name": result.get("release_name") or "",
                "release_url": result.get("release_url") or "",
                "asset_name": result.get("asset_name") or "",
                "asset_url": result.get("asset_url") or "",
                "asset_size": result.get("asset_size") or 0,
                "notes": result.get("notes") or "",
                "error": result.get("error") or "",
                "last_source": result.get("source") or "github",
            })
            # keep ignored_version unless this result explicitly carries one
            saved = save_update_state(merged, path)
            result["ignored_version"] = saved.get("ignored_version", "")
        except Exception:
            pass
    return result


def has_update(state: dict[str, Any] | None = None, current_version: Any = None) -> bool:
    """True when the recorded latest version is newer than the running app.

    The comparison uses the installed APP_VERSION by default so a cached state
    from an older app (e.g. before an upgrade) cannot report a stale update.
    """
    data = normalize_update_state(state if state is not None else load_update_state())
    current = normalize_version(current_version or paths.APP_VERSION)
    return bool(data.get("latest_version")) and is_newer(data.get("latest_version"), current)


def set_ignored_version(version: Any, path: Path | str | None = None) -> dict[str, Any]:
    """Set (or clear, with an empty value) the ignored release version."""
    state = load_update_state(path)
    state["ignored_version"] = normalize_version(version)
    return save_update_state(state, path)


def should_auto_check(
    interval_hours: Any = DEFAULT_INTERVAL_HOURS,
    *,
    now: float | None = None,
    state: dict[str, Any] | None = None,
    current_version: Any = None,
) -> bool:
    """Whether the interval since the last successful/attempted check has passed."""
    data = normalize_update_state(state if state is not None else load_update_state())
    current = normalize_version(current_version or paths.APP_VERSION)
    try:
        hours = int(float(interval_hours))
    except Exception:
        hours = DEFAULT_INTERVAL_HOURS
    hours = max(1, min(MAX_INTERVAL_HOURS, hours))
    now_epoch = time.time() if now is None else float(now)
    last = _as_int(data.get("last_check_at"), 0)
    # A version change (upgrade) should trigger a fresh check at startup.
    if data.get("current_version") and data.get("current_version") != current:
        return True
    if last <= 0:
        return True
    return (now_epoch - last) >= hours * 3600


def auto_update_settings() -> dict[str, Any]:
    """Read the auto-update settings with safe defaults for older configs."""
    enabled = True
    on_startup = True
    interval = DEFAULT_INTERVAL_HOURS
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    if isinstance(cfg, dict):
        def _bool(key: str, default: bool) -> bool:
            value = cfg.get(key, default)
            if isinstance(value, bool):
                return value
            if value is None:
                return default
            if isinstance(value, str):
                return value.strip().lower() not in ("", "0", "false", "no", "off", "否", "关")
            return bool(value)
        enabled = _bool("ENABLE_AUTO_UPDATE", True)
        on_startup = _bool("UPDATE_CHECK_ON_STARTUP", True)
        raw_interval = cfg.get("UPDATE_CHECK_INTERVAL_HOURS", DEFAULT_INTERVAL_HOURS)
        try:
            interval = DEFAULT_INTERVAL_HOURS if raw_interval is None else int(raw_interval)
        except Exception:
            interval = DEFAULT_INTERVAL_HOURS
        interval = max(1, min(MAX_INTERVAL_HOURS, interval))
    return {"enabled": enabled, "on_startup": on_startup, "interval_hours": interval}


def format_last_check(timestamp: Any) -> str:
    try:
        epoch = float(timestamp or 0)
    except Exception:
        epoch = 0.0
    if epoch <= 0:
        return "尚未检查"
    try:
        return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "尚未检查"

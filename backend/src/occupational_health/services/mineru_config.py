"""Runtime MinerU configuration stored outside .env.

The settings page writes ``<data>/settings.json`` so users can switch between
the local parser, mineru.net and a self-hosted MinerU API without editing env
files or restarting the service.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from occupational_health.core.errors import ApiError

MODE_LOCAL = "local"
MODE_CLOUD = "cloud"
MODE_SELFHOSTED = "selfhosted"
MODES = (MODE_LOCAL, MODE_CLOUD, MODE_SELFHOSTED)
TIERS = ("flash", "basic", "standard", "advanced")
CLOUD_TIER = "standard"
_UNSET = object()


@dataclass(frozen=True)
class MineruConfig:
    mode: str = MODE_LOCAL
    api_key: str | None = None
    remote_url: str | None = None
    tier: str = "standard"

    @property
    def remote(self) -> bool:
        return self.mode in (MODE_CLOUD, MODE_SELFHOSTED)


def settings_path(settings) -> Path | None:
    storage_root = getattr(settings, "storage_root", None)
    if not storage_root:
        return None
    root = Path(storage_root).resolve()
    data_dir = root.parent if root.name.lower() == "storage" else root
    return data_dir / "settings.json"


def _read(settings) -> dict:
    path = settings_path(settings)
    if not path or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _env_mode(settings) -> str:
    if getattr(settings, "mineru_remote_url", None):
        return MODE_SELFHOSTED
    if getattr(settings, "mineru_remote", False):
        return MODE_CLOUD
    return MODE_LOCAL


def _env_key(settings) -> str | None:
    key = getattr(settings, "mineru_api_key", None)
    return key.get_secret_value() if key else None


def load_mineru_config(settings) -> MineruConfig:
    stored = _read(settings).get("mineru") or {}
    if not isinstance(stored, dict):
        stored = {}
    mode = stored.get("mode") or _env_mode(settings)
    if mode not in MODES:
        mode = MODE_LOCAL
    if "api_key" in stored:
        api_key = stored.get("api_key")
    else:
        api_key = _env_key(settings)
    remote_url = (
        stored.get("remote_url")
        if "remote_url" in stored
        else getattr(settings, "mineru_remote_url", None)
    )
    tier = stored.get("tier") or getattr(settings, "mineru_tier", "standard")
    if tier not in TIERS:
        tier = "standard"
    if mode == MODE_CLOUD:
        tier = CLOUD_TIER
    return MineruConfig(
        mode=mode,
        api_key=api_key or None,
        remote_url=remote_url or None,
        tier=tier,
    )


def save_mineru_config(
    settings,
    *,
    mode: str,
    api_key: object = _UNSET,
    remote_url: object = _UNSET,
    tier: str | None = None,
) -> MineruConfig:
    if mode not in MODES:
        raise ApiError(400, "MINERU_MODE_INVALID", "解析方式无效")
    current = load_mineru_config(settings)

    if api_key is _UNSET:
        key = current.api_key
    elif api_key is None or api_key == "":
        key = None
    else:
        key = str(api_key).strip() or None

    if remote_url is _UNSET:
        url = current.remote_url
    elif remote_url is None or remote_url == "":
        url = None
    else:
        url = str(remote_url).strip() or None

    if mode == MODE_CLOUD and not key:
        raise ApiError(400, "MINERU_KEY_REQUIRED", "使用 MinerU 官方云需要填写 API Key")
    if mode == MODE_SELFHOSTED and not url:
        raise ApiError(400, "MINERU_URL_REQUIRED", "使用自建服务需要填写服务地址")

    resolved_tier = CLOUD_TIER if mode == MODE_CLOUD else (tier or current.tier)
    if resolved_tier not in TIERS:
        raise ApiError(400, "MINERU_TIER_INVALID", "解析档位无效")

    data = _read(settings)
    data["mineru"] = {
        "mode": mode,
        "api_key": key,
        "remote_url": url,
        "tier": resolved_tier,
    }
    path = settings_path(settings)
    if path is None:
        raise ApiError(500, "MINERU_SETTINGS_UNAVAILABLE", "设置文件路径不可用")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(temporary, path)
    return load_mineru_config(settings)


def public_mineru_config(config: MineruConfig) -> dict:
    hint = f"…{config.api_key[-4:]}" if config.api_key else None
    return {
        "mode": config.mode,
        "api_key_set": bool(config.api_key),
        "api_key_hint": hint,
        "remote_url": config.remote_url,
        "tier": config.tier,
    }

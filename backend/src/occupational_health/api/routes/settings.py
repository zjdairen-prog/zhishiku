from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from occupational_health.api.dependencies.auth import require_admin
from occupational_health.core.errors import success
from occupational_health.core.security import PrincipalData
from occupational_health.services.mineru_config import (
    load_mineru_config,
    public_mineru_config,
    save_mineru_config,
)

router = APIRouter(prefix="/settings", tags=["Settings"])


class MineruSettingsUpdate(BaseModel):
    mode: str
    # 省略表示保留原密钥；传空字符串表示清除。
    api_key: str | None = None
    remote_url: str | None = None
    tier: str | None = None


@router.get("/mineru")
def get_mineru_settings(
    request: Request,
    _principal: PrincipalData = Depends(require_admin),
) -> dict:
    return success(public_mineru_config(load_mineru_config(request.app.state.settings)))


@router.put("/mineru")
def update_mineru_settings(
    request: Request,
    payload: MineruSettingsUpdate,
    _principal: PrincipalData = Depends(require_admin),
) -> dict:
    values = payload.model_dump(exclude_unset=True)
    mode = values.pop("mode")
    config = save_mineru_config(request.app.state.settings, mode=mode, **values)
    return success(public_mineru_config(config))

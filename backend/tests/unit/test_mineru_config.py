from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from occupational_health.core.errors import ApiError
from occupational_health.services.mineru_config import (
    MODE_CLOUD,
    MODE_LOCAL,
    MODE_SELFHOSTED,
    load_mineru_config,
    public_mineru_config,
    save_mineru_config,
)


def settings_for(tmp_path, **overrides):
    values = dict(
        storage_root=tmp_path / "storage",
        mineru_remote=False,
        mineru_remote_url=None,
        mineru_api_key=None,
        mineru_tier="basic",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def test_save_cloud_key_is_persisted_and_masked(tmp_path) -> None:
    settings = settings_for(tmp_path)
    config = save_mineru_config(settings, mode=MODE_CLOUD, api_key="sk-test-1234")
    assert config.mode == MODE_CLOUD
    assert config.tier == "standard"
    assert (tmp_path / "settings.json").is_file()
    public = public_mineru_config(load_mineru_config(settings))
    assert public["api_key_set"] is True
    assert public["api_key_hint"] == "…1234"
    assert "sk-test" not in str(public)


def test_cloud_requires_key(tmp_path) -> None:
    settings = settings_for(tmp_path)
    with pytest.raises(ApiError) as caught:
        save_mineru_config(settings, mode=MODE_CLOUD)
    assert caught.value.code == "MINERU_KEY_REQUIRED"


def test_selfhosted_requires_url(tmp_path) -> None:
    settings = settings_for(tmp_path)
    with pytest.raises(ApiError) as caught:
        save_mineru_config(settings, mode=MODE_SELFHOSTED, api_key="k")
    assert caught.value.code == "MINERU_URL_REQUIRED"


def test_empty_key_clears_only_without_cloud(tmp_path) -> None:
    settings = settings_for(tmp_path)
    save_mineru_config(settings, mode=MODE_LOCAL, api_key="sk-1")
    config = save_mineru_config(settings, mode=MODE_LOCAL, api_key="")
    assert config.api_key is None


def test_env_is_fallback_before_first_save(tmp_path) -> None:
    settings = settings_for(tmp_path, mineru_remote=True, mineru_api_key=SecretStr("sk-env"))
    config = load_mineru_config(settings)
    assert config.mode == MODE_CLOUD
    assert config.api_key == "sk-env"
    assert config.tier == "standard"

from pathlib import Path
from types import SimpleNamespace

from pydantic import SecretStr

from occupational_health.services.extraction.mineru import MineruAdapter

KIT = Path("C:/tmp/a/b/mineru-kit.exe")


def make(**overrides):
    values = dict(
        mineru_kit_path=KIT,
        mineru_tier="standard",
        mineru_remote=False,
        mineru_remote_url=None,
        mineru_api_key=None,
        mineru_segment_pages=10,
    )
    values.update(overrides)
    return MineruAdapter(SimpleNamespace(**values))


def test_local_command_has_no_remote_flags() -> None:
    command = make()._build_command(Path("a.pdf"), Path("out"), None)
    assert "--remote" not in command
    assert "--api-key" not in command
    assert "--pages" not in command


def test_official_remote_command() -> None:
    command = make(
        mineru_remote=True, mineru_api_key=SecretStr("sk-test")
    )._build_command(Path("a.pdf"), Path("out"), (1, 5))
    assert "--remote" in command
    assert command[command.index("--api-key") + 1] == "sk-test"
    assert command[command.index("--pages") + 1] == "1-5"


def test_self_hosted_remote_url() -> None:
    command = make(
        mineru_remote_url="http://gpu:9000", mineru_api_key=SecretStr("k")
    )._build_command(Path("a.pdf"), Path("out"), None)
    assert "--remote-url" in command
    assert "http://gpu:9000" in command
    assert "--remote" not in command


def test_remote_uses_single_segment() -> None:
    adapter = make(mineru_remote=True, mineru_api_key=SecretStr("k"))
    assert adapter._page_ranges(25) == [None]


def test_local_segments_by_page_size() -> None:
    adapter = make(mineru_segment_pages=10)
    assert adapter._page_ranges(25) == [(1, 10), (11, 20), (21, 25)]

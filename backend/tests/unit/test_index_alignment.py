"""Read-only deployment audit should distinguish physical IDs and visible hits."""

import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

SCRIPT = Path(__file__).resolve().parents[3] / "deploy/scripts/check_index_alignment.py"
compare = runpy.run_path(str(SCRIPT))["compare"]


def test_skip_hidden_and_detect_id_swap_despite_same_count():
    client = Mock()
    client.count.return_value.count = 4
    client.scroll.side_effect = [
        ([SimpleNamespace(id="a")], "next"),
        ([SimpleNamespace(id="c")], None),
    ]
    result = compare(client, {"a", "b"})
    assert result == {
        "expected": 2,
        "visible": 2,
        "total": 4,
        "inactive": 2,
        "missing": 1,
        "unexpected": 1,
    }
    assert client.scroll.call_args.kwargs["offset"] == "next"
    for call in client.scroll.call_args_list:
        assert not call.kwargs["with_vectors"] and not call.kwargs["with_payload"]
        required = call.kwargs["scroll_filter"].must[0]
        assert required.key == "index_visible" and required.match.value is True


def test_missing_collection_only_ok_on_empty_database():
    client = Mock()
    client.collection_exists.return_value = False
    assert compare(client, set())["missing"] == 0
    assert compare(client, {"active"})["missing"] == 1
    client.scroll.assert_not_called()

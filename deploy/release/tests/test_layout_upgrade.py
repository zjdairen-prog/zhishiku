"""Synthetic checks for per-document OCR migration receipts."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import repair_extraction as repair


def test_only_changed_layout_replays_once():
    rules = {
        "old": {"blank": [1]},
        "new": {"layout_version": 2, "blank": [4]},
        "rotate": {"layout_version": 2, "turn": [5]},
    }
    done = dict.fromkeys(rules, "ocr-20261230-1")

    def pending():
        return {
            key
            for key, rule in rules.items()
            if done.get(key) != repair._receipt_version(rule)
        }

    assert pending() == {"new", "rotate"}
    for key in pending():
        done[key] = repair._receipt_version(rules[key])
    assert not pending()
    assert done["old"] == repair.VERSION != done["new"]
    assert done["new"] == done["rotate"]


@pytest.mark.parametrize("key", ["turn", "ocr", "section_pages"])
def test_rebuild_existing_rules_and_watermarks(key):
    assert repair._requires_rebuild({key: [2]})
    assert not repair._requires_rebuild({"blank": [2]})
    assert repair._requires_rebuild({"blank": [2], "layout_version": 2})

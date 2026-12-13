"""The Polish translation has exactly the keys and placeholders of the English source."""

import json
import re
from pathlib import Path

TRANSLATIONS = Path(__file__).parent.parent / "custom_components" / "boneio" / "translations"


def _flatten(node: object, prefix: str = "") -> dict[str, str]:
    """Map every dotted key path to its text."""
    if isinstance(node, dict):
        return {path: text for key, value in node.items() for path, text in _flatten(value, f"{prefix}{key}.").items()}
    return {prefix.rstrip("."): str(node)}


def test_pl_has_the_keys_of_en() -> None:
    """Both files hold the same keys, and every text the same placeholders."""
    en = _flatten(json.loads((TRANSLATIONS / "en.json").read_text(encoding="utf-8")))
    pl = _flatten(json.loads((TRANSLATIONS / "pl.json").read_text(encoding="utf-8")))
    assert pl.keys() == en.keys()
    placeholders = {key: sorted(re.findall(r"\{(\w+)\}", text)) for key, text in en.items()}
    assert {key: sorted(re.findall(r"\{(\w+)\}", text)) for key, text in pl.items()} == placeholders

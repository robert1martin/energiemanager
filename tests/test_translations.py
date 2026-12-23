"""Translation sanity checks."""

import json
import pathlib
import re

import pytest

BASE = pathlib.Path(__file__).parents[1] / "custom_components" / "energiemanager"
FILES = [BASE / "strings.json", *sorted((BASE / "translations").glob("*.json"))]
PLACEHOLDERS = {"main", "secondary"}


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}/{k}")
    elif isinstance(obj, str):
        yield path, obj


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_placeholders_only_in_entity_names(file):
    """HA resolves translation_placeholders only for entity names, not states."""
    data = json.loads(file.read_text(encoding="utf-8"))
    for path, text in _walk(data):
        found = set(re.findall(r"\{(\w+)\}", text))
        if not found:
            continue
        assert path.startswith("/entity/") and path.endswith("/name"), f"{file.name}{path}: {text}"
        assert found <= PLACEHOLDERS, f"{file.name}{path}: {text}"


def test_same_keys_in_all_languages():
    def keys(f):
        return {p for p, _ in _walk(json.loads(f.read_text(encoding="utf-8")))}

    ref = keys(FILES[0])
    for f in FILES[1:]:
        assert keys(f) == ref, f.name

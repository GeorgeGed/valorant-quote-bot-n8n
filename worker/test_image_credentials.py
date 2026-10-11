"""Flickr credentials live in deployment variables, never tracked code."""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

WORKER = Path(__file__).parent
sys.path.insert(0, str(WORKER))


def test_image_module_contains_no_credential_literals():
    source = WORKER / "hermes_images" / "__init__.py"
    tree = ast.parse(source.read_text())
    leaked = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        if not any(word in target.id.upper() for word in ("KEY", "SECRET")):
            continue
        if isinstance(node.value, ast.Constant) and node.value.value:
            leaked.append(target.id)
    assert leaked == []


def test_image_key_comes_from_environment(monkeypatch):
    import hermes_images

    with monkeypatch.context() as scoped:
        scoped.setenv("FLICKR_API_KEY", "test-flickr-key")
        importlib.reload(hermes_images)
        assert hermes_images.DEFAULT_API_KEY == "test-flickr-key"
    importlib.reload(hermes_images)


def test_bundled_image_rosters_are_present_in_the_source_tree():
    assets = WORKER / "hermes_images" / "assets"
    assert sorted(path.name for path in assets.glob("*.json")) == [
        "roster.json",
        "stars.json",
    ]

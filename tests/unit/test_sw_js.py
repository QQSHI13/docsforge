"""Checks for the DocsForge service worker source and minified template."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC_SW = ROOT / "src" / "assets" / "javascripts" / "sw.js"
BUILT_SW = ROOT / "docsforge" / "templates" / "assets" / "javascripts" / "sw.js"


def test_sw_placeholders_survive_minification() -> None:
    for path in (SRC_SW, BUILT_SW):
        text = path.read_text(encoding="utf-8")
        assert "__DOCSFORGE_BASE_URL__" in text
        assert "__DOCSFORGE_BUILD_HASH__" in text


def test_sw_manifest_url_resolved_against_scope() -> None:
    for path in (SRC_SW, BUILT_SW):
        text = path.read_text(encoding="utf-8")
        assert "self.registration.scope" in text
        assert "cache-manifest.json" in text

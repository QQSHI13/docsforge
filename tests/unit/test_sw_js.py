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


def test_sw_cache_lifecycle_safety_invariants() -> None:
    src = SRC_SW.read_text(encoding="utf-8")
    built = BUILT_SW.read_text(encoding="utf-8")
    # Never wipe unrelated origin caches on activate
    assert "n.startsWith('docsforge-')" in src
    # Persist the new manifest only after syncCacheFromManifest completes
    sync_idx = src.index("await queueSyncCache(data)")
    put_idx = src.index("await cache.put(MANIFEST_URL, clone)")
    assert sync_idx < put_idx, "manifest must be saved to META_CACHE after sync, not before"
    # Background manifest refresh is tied to SW lifetime via event.waitUntil
    assert "e.waitUntil(bg)" in src and "e.waitUntil(p)" in src
    # Assets are stored under canonical queryless URLs and HTML 404s never cached under asset keys
    assert "cleanUrl.search = ''" in src
    assert "text/html" in src
    for marker in ("startsWith(", "docsforge-", "waitUntil(", ".search="):
        assert marker in built, f"{marker!r} missing from built sw.js"

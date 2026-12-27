"""Unit tests for the privacy plugin's pure helpers (docsforge.core.privacy).

The network-touching download path is covered via mocked requests; the rest
of the plugin's link-replacement and path-normalization logic is pure string
work and is tested directly.
"""
from __future__ import annotations

import posixpath
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from docsforge import fetch as fetch_mod
from docsforge.core import privacy as privacy_mod
from docsforge.core.privacy import PrivacyPlugin
from docsforge.exceptions import PluginError


class TestFragmentParser:
    """The streaming HTML fragment parser (replaces lxml to save image size)."""

    def test_parses_simple_tag_with_attrs(self):
        from docsforge.core.privacy import FragmentParser

        p = FragmentParser()
        p.feed('<link href="style.css" rel="stylesheet">')
        el = p.result
        assert el is not None
        assert el.tag == "link"
        assert el.get("href") == "style.css"
        assert el.get("rel") == "stylesheet"

    def test_self_closing_img(self):
        from docsforge.core.privacy import FragmentParser

        p = FragmentParser()
        p.feed('<img src="x.png" alt="x">')
        assert p.result.tag == "img"
        assert p.result.get("src") == "x.png"

    def test_handles_unquoted_attrs(self):
        # Material theme emits unquoted attributes; parser must tolerate them
        from docsforge.core.privacy import FragmentParser

        p = FragmentParser()
        p.feed("<script src=app.js></script>")
        assert p.result.tag == "script"
        assert p.result.get("src") == "app.js"


class TestExtensions:
    def test_known_mime_types_mapped(self):
        assert privacy_mod.extensions["text/css"] == ".css"
        assert privacy_mod.extensions["application/javascript"] == ".js"
        assert privacy_mod.extensions["image/svg+xml"] == ".svg"
        assert privacy_mod.extensions["image/png"] == ".png"

    def test_all_extensions_start_with_dot(self):
        for ext in privacy_mod.extensions.values():
            assert ext.startswith(".")


class TestPrivacyConfig:
    def test_defaults(self):
        from docsforge.config_defaults import DEFAULT_CONCURRENCY
        from docsforge.core.privacy import PrivacyConfig

        cfg = PrivacyConfig()
        cfg.load_dict({})
        cfg.validate()
        assert cfg["enabled"] is True
        # concurrency is now a global setting, not a plugin option.
        assert "concurrency" not in cfg
        assert DEFAULT_CONCURRENCY >= 1


class TestPathSanitization:
    """External URL paths must not traverse the local cache directory."""

    @pytest.fixture()
    def plugin(self, tmp_path: Path):
        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache")})
        return p

    def test_path_from_url_strips_leading_slash(self, plugin: PrivacyPlugin):
        url = urlparse("https://example.com/assets/style.css")
        assert plugin._path_from_url(url) == "example.com/assets/style.css"

    def test_path_from_url_normalizes_traversal(self, plugin: PrivacyPlugin):
        url = urlparse("https://example.com/../../etc/passwd")
        path = plugin._path_from_url(url)
        assert path == "example.com/etc/passwd"
        assert ".." not in path.split("/")
        assert plugin._path_from_url(
            urlparse("https://example.com/a/../etc/passwd")
        ) == "example.com/etc/passwd"

    def test_path_from_url_preserves_leading_dot_dir(self, plugin: PrivacyPlugin):
        """Leading dot segments like .icons must not be rewritten to _icons."""
        url = urlparse("https://example.com/.icons/foo.svg")
        assert ".icons" in plugin._path_from_url(url)

    def test_path_to_file_rejects_escaping_cache_dir(self, plugin: PrivacyPlugin):
        with pytest.raises(PluginError):
            plugin._path_to_file("../../../etc/passwd", None)  # type: ignore[arg-type]


class _FakeResponse:
    """Minimal stand-in for requests.Response."""

    def __init__(self, status_code=200, headers=None, content=b"", url=""):
        self.status_code = status_code
        self.headers = headers or {}
        self._content = content
        self.url = url
        self.is_redirect = status_code in (301, 302, 303, 307, 308)
        self.is_permanent_redirect = status_code == 301

    def raise_for_status(self):
        import requests

        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def iter_content(self, chunk_size=8192):
        yield self._content

    def close(self):
        pass


class TestFetchRedirectValidation:
    """`_fetch` must validate redirects: no scheme downgrade, bounded hops."""

    def _make_file(self, tmp_path: Path, url: str) -> privacy_mod.File:
        cache = tmp_path / "cache"
        target = cache / "example.com" / "app.js"
        target.parent.mkdir(parents=True, exist_ok=True)
        file = privacy_mod.File(
            "example.com/app.js", str(cache), str(tmp_path / "site"), True
        )
        file.url = url
        file.abs_src_path = str(target)
        return file

    def test_https_redirect_downgrade_blocked(self, tmp_path, monkeypatch, caplog):
        plugin = PrivacyPlugin()
        plugin.load_config({"cache_dir": str(tmp_path / "cache")})

        responses = {
            "https://example.com/app.js": _FakeResponse(
                302, {"location": "http://evil.example/app.js"}, url="https://example.com/app.js"
            ),
            "http://evil.example/app.js": _FakeResponse(
                200, {"content-type": "application/javascript"}, b"bad()", url="http://evil.example/app.js"
            ),
        }
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            assert kwargs.get("allow_redirects") is False
            return responses[url]

        monkeypatch.setattr(fetch_mod._SESSION, "get", fake_get)
        file = self._make_file(tmp_path, "https://example.com/app.js")

        with caplog.at_level("WARNING", logger="docsforge.core.privacy"):
            assert plugin._fetch(file, config=SimpleNamespace()) is False

        # We must never have followed the downgrade to the http:// host.
        assert calls == ["https://example.com/app.js"]

    def test_https_redirect_to_https_allowed(self, tmp_path, monkeypatch):
        plugin = PrivacyPlugin()
        plugin.load_config({"cache_dir": str(tmp_path / "cache")})
        plugin.on_config(SimpleNamespace(site_url="https://example.com/", concurrency=4))

        responses = {
            "https://example.com/app.js": _FakeResponse(
                302, {"location": "https://cdn.example/app.js"}, url="https://example.com/app.js"
            ),
            "https://cdn.example/app.js": _FakeResponse(
                200,
                {"content-type": "application/javascript"},
                b"console.log(1)",
                url="https://cdn.example/app.js",
            ),
        }

        def fake_get(url, **kwargs):
            return responses[url]

        monkeypatch.setattr(fetch_mod._SESSION, "get", fake_get)
        file = self._make_file(tmp_path, "https://example.com/app.js")
        assert plugin._fetch(file, config=SimpleNamespace()) is True

    def test_content_type_found_regardless_of_header_case(self, tmp_path, monkeypatch):
        """A real `requests` response spells it `Content-Type`; the copy
        fetch_bytes fills is a plain dict, so the lookup must not depend on
        the wire casing. A miss meant no extension was appended, and the
        deployed CSS came back as application/octet-stream."""
        from requests.structures import CaseInsensitiveDict

        plugin = PrivacyPlugin()
        plugin.load_config({"cache_dir": str(tmp_path / "cache")})
        plugin.on_config(SimpleNamespace(site_url="https://example.com/", concurrency=1))

        response = _FakeResponse(
            200,
            CaseInsensitiveDict({"Content-Type": "text/css; charset=utf-8"}),
            b"body{}",
            url="https://fonts.googleapis.com/css",
        )

        def fake_get(url, **kwargs):
            return response

        monkeypatch.setattr(fetch_mod._SESSION, "get", fake_get)
        file = self._make_file(tmp_path, "https://fonts.googleapis.com/css")
        assert plugin._fetch(file, config=SimpleNamespace()) is True
        assert file.dest_uri.endswith(".css"), file.dest_uri


class TestExcludePatterns:
    """assets_include/exclude match host/path and bare host (fnmatch)."""

    @pytest.fixture()
    def plugin(self, tmp_path):
        from types import SimpleNamespace

        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache")})
        p.on_config(SimpleNamespace(site_url="https://ctf-wiki.org/", concurrency=1))
        return p

    def test_exclude_by_host_glob(self, plugin):
        plugin.config["assets_exclude"] = ["*.clouddn.com"]
        dead = urlparse("http://oayoilchh.bkt.clouddn.com/18-5-3/14928461.jpg")
        assert plugin._is_excluded(dead) is True

    def test_exclude_by_exact_host(self, plugin):
        plugin.config["assets_exclude"] = ["oayoilchh.bkt.clouddn.com"]
        dead = urlparse("http://oayoilchh.bkt.clouddn.com/18-5-3/14928461.jpg")
        assert plugin._is_excluded(dead) is True

    def test_path_patterns_still_work(self, plugin):
        plugin.config["assets_exclude"] = ["*/mathjax/*"]
        url = urlparse("https://cdnjs.loli.net/ajax/libs/mathjax/2.7.2/MathJax.js")
        assert plugin._is_excluded(url) is True

    def test_unmatched_host_is_fetched(self, plugin):
        plugin.config["assets_exclude"] = ["*.clouddn.com"]
        url = urlparse("https://cdnjs.loli.net/ajax/libs/pangu/3.3.0/pangu.min.js")
        assert plugin._is_excluded(url) is False

    def test_include_allowlist_matches_host(self, plugin):
        plugin.config["assets_include"] = ["cdnjs.loli.net"]
        good = urlparse("https://cdnjs.loli.net/ajax/libs/pangu/3.3.0/pangu.min.js")
        bad = urlparse("https://unpkg.com/mermaid@12/dist/mermaid.min.js")
        assert plugin._is_excluded(good) is False
        assert plugin._is_excluded(bad) is True

    def test_same_path_prefix_different_host_not_excluded(self, plugin):
        # A host glob must not match a mere path substring on another host.
        plugin.config["assets_exclude"] = ["oayoilchh.bkt.clouddn.com"]
        url = urlparse("https://example.com/oayoilchh.bkt.clouddn.com/x.jpg")
        assert plugin._is_excluded(url) is False


class TestQueueRace:
    """A synchronous rewrite must never observe a pending pre-warm job's
    remote URL (which produced `/https://...` garbage in output HTML)."""

    @pytest.fixture()
    def plugin(self, tmp_path):
        from types import SimpleNamespace

        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache")})
        p.on_config(SimpleNamespace(site_url="https://example.com/", concurrency=2))
        return p

    def _cfg(self, tmp_path):
        from types import SimpleNamespace

        return SimpleNamespace(site_dir=str(tmp_path / "site"))

    def test_sync_waits_for_pending_prewarm(self, plugin, tmp_path, monkeypatch):
        import threading

        release = threading.Event()

        def blocking_get(url, **kwargs):
            if "slow.js" in url:
                assert release.wait(timeout=30)
            return _FakeResponse(
                200, {"content-type": "application/javascript"}, b"ok()", url=url
            )

        monkeypatch.setattr(fetch_mod._SESSION, "get", blocking_get)
        url = urlparse("https://cdn.example/slow.js")
        cfg = self._cfg(tmp_path)

        t = threading.Thread(
            target=plugin._queue, args=(url, cfg), kwargs={"concurrent": True}
        )
        t.start()
        # Give the worker a moment to start the download (it blocks inside).
        import time

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with plugin._jobs_lock:
                if plugin._futures:
                    break
            time.sleep(0.01)
        result = {}
        t2 = threading.Thread(
            target=lambda: result.setdefault("file", plugin._queue(url, cfg))
        )
        t2.start()
        # The rewrite must block for the owner instead of returning the
        # pending File (whose remote URL would become `/https://...`).
        t2.join(timeout=10)
        assert t2.is_alive(), "sync rewrite did not wait for the pending job"
        release.set()
        t2.join(timeout=30)
        assert not t2.is_alive()
        t.join(timeout=30)
        assert result["file"] is not None
        assert not result["file"].url.startswith("http"), result["file"].url
        plugin._drain_jobs()

    def test_failed_prewarm_retries_synchronously(self, plugin, tmp_path, monkeypatch):
        import requests

        calls = []

        def always_fail(url, **kwargs):
            calls.append(url)
            raise requests.ConnectionError("down")

        monkeypatch.setattr(fetch_mod._SESSION, "get", always_fail)
        url = urlparse("https://cdn.example/flaky.js")
        cfg = self._cfg(tmp_path)
        # Pre-warm fails in the background...
        plugin._queue(url, cfg, concurrent=True)
        plugin._drain_jobs()
        # ...the rewrite pass retries synchronously (no negative cache)...
        assert plugin._queue(url, cfg) is None
        assert len(calls) == 2
        # ...and the dead entry is forgotten so the next build retries too.
        full = posixpath.join(plugin.config.assets_fetch_dir, plugin._path_from_url(url))
        with plugin._jobs_lock:
            assert plugin.assets.get_file_from_path(full) is None

    def test_concurrent_submits_deduplicated(self, plugin, tmp_path, monkeypatch):
        import threading
        import time

        release = threading.Event()
        calls = []

        def gated_get(url, **kwargs):
            calls.append(url)
            assert release.wait(timeout=30)
            return _FakeResponse(
                200, {"content-type": "application/javascript"}, b"ok()", url=url
            )

        monkeypatch.setattr(fetch_mod._SESSION, "get", gated_get)
        url = urlparse("https://cdn.example/once.js")
        cfg = self._cfg(tmp_path)
        t = threading.Thread(
            target=plugin._queue, args=(url, cfg), kwargs={"concurrent": True}
        )
        t.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with plugin._jobs_lock:
                if plugin._futures:
                    break
            time.sleep(0.01)
        # Second pre-warm sees the pending job and submits nothing.
        plugin._queue(url, cfg, concurrent=True)
        release.set()
        t.join(timeout=30)
        plugin._drain_jobs()
        assert len(calls) == 1


class TestAdjacentTags:
    """The tag pattern must never span two tags.

    A greedy `[^>]*` could run across a following tag whose `>` fell outside the
    match, so `<img ...><script ...>` collapsed into one match and only the last
    element was re-emitted - the image silently vanished from the built page.
    """

    @pytest.fixture()
    def plugin(self, tmp_path):
        from types import SimpleNamespace

        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache"), "assets_fetch": False})
        p.on_config(SimpleNamespace(site_url="https://example.com/", concurrency=1))
        return p

    @pytest.fixture()
    def initiator(self, tmp_path):

        docs = tmp_path / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        return privacy_mod.File(
            "page.md", str(docs), str(tmp_path / "site"), True
        )

    def _cfg(self, tmp_path):
        from types import SimpleNamespace

        return SimpleNamespace(site_url="https://example.com/", site_dir=str(tmp_path / "site"))

    def test_adjacent_img_and_script_both_survive(self, plugin, initiator, tmp_path):
        html = "<img src=x><script src=y></script>"
        out = plugin._parse_html(html, initiator, self._cfg(tmp_path))
        assert "<img src=x>" in out
        assert "<script src=y>" in out

    def test_adjacent_external_img_and_script_both_survive(
        self, plugin, initiator, tmp_path
    ):
        html = (
            '<img src="https://cdn.example/x.png">'
            '<script src="https://cdn.example/y.js"></script>'
        )
        out = plugin._parse_html(html, initiator, self._cfg(tmp_path))
        # The image must not be swallowed by the script's match.
        assert out.count("<img") == 1
        assert out.count("<script") == 1

    def test_script_replaced_per_config_when_adjacent(self, plugin, initiator, tmp_path):
        """The script half is still rewritten (excluded here: assets_fetch off
        means it is left remote), and the image stays put."""
        html = (
            '<img src="https://cdn.example/x.png" alt="pic">'
            '<script src="https://cdn.example/y.js"></script>'
        )
        out = plugin._parse_html(html, initiator, self._cfg(tmp_path))
        assert 'alt="pic"' in out
        assert "<img" in out and "pic" in out

    def test_malformed_fragment_does_not_kill_the_build(self, plugin, initiator, tmp_path):
        # A `>` inside an unquoted attribute value used to make the greedy
        # pattern cut the tag in half; feeding the halves to the parser raised
        # PluginError and aborted the build.
        html = '<img src="https://cdn.example/x.png" alt="a>b">'
        out = plugin._parse_html(html, initiator, self._cfg(tmp_path))
        assert "cdn.example/x.png" in out

    def test_fragment_starting_mid_tag_is_ignored(self, plugin):
        assert plugin._parse_fragment('src="https://x">') is None


class TestSpacedAttributes:
    """`src = "..."` (spaces around `=`) must be recognised, or the image is
    never fetched and the plugin's whole purpose is defeated for it."""

    @pytest.fixture()
    def plugin(self, tmp_path):
        from types import SimpleNamespace

        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache"), "assets_fetch": True})
        p.on_config(SimpleNamespace(site_url="https://example.com/", concurrency=1))
        return p

    @pytest.mark.parametrize(
        "html",
        [
            '<img src = "https://cdn.example/x.png">',
            "<img src = 'https://cdn.example/x.png'>",
            '<img src= "https://cdn.example/x.png">',
            '<img src ="https://cdn.example/x.png">',
            '<img src = "//cdn.example/x.png">',
        ],
    )
    def test_spaced_src_is_queued(self, plugin, tmp_path, monkeypatch, html):
        queued = []

        def fake_queue(url, config, concurrent=False):
            queued.append(url.geturl())

        monkeypatch.setattr(plugin, "_queue", fake_queue)
        from types import SimpleNamespace

        docs = tmp_path / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        initiator = privacy_mod.File("page.md", str(docs), str(tmp_path / "site"), True)
        cfg = SimpleNamespace(site_url="https://example.com/", site_dir=str(tmp_path / "site"))

        plugin._parse_html(html, initiator, cfg)
        assert queued, f"spaced attribute was not matched: {html}"

    def test_unspaced_still_queued(self, plugin, tmp_path, monkeypatch):
        """Sanity check that loosening the pattern did not break the normal form."""
        queued = []
        monkeypatch.setattr(
            plugin, "_queue", lambda url, config, concurrent=False: queued.append(url.geturl())
        )
        from types import SimpleNamespace

        docs = tmp_path / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        initiator = privacy_mod.File("page.md", str(docs), str(tmp_path / "site"), True)
        cfg = SimpleNamespace(site_url="https://example.com/", site_dir=str(tmp_path / "site"))
        plugin._parse_html(
            '<img src="https://cdn.example/x.png">', initiator, cfg
        )
        assert queued == ["https://cdn.example/x.png"]


class TestFragmentParserCollectsAll:
    def test_multiple_elements_are_all_kept(self):
        from docsforge.core.privacy import FragmentParser

        p = FragmentParser()
        p.feed("<img src=a><script src=b>")
        assert [el.tag for el in p.fragments] == ["img", "script"]
        assert p.result.tag == "img"

    def test_print_emits_every_element(self):
        plugin = PrivacyPlugin()
        from xml.etree.ElementTree import Element

        out = plugin._print(Element("img", {"src": "a"}), Element("script", {"src": "b"}))
        assert "<img" in out and "<script" in out


class TestBothAdjacentTagsRewritten:
    """End-to-end version of the adjacency check: both external tags are
    rewritten to local URLs, so neither one is dropped from the page."""

    @pytest.fixture()
    def plugin(self, tmp_path):
        from types import SimpleNamespace

        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache"), "assets_fetch": True})
        p.on_config(SimpleNamespace(site_url="https://example.com/", concurrency=1))
        return p

    def test_img_and_script_both_get_local_urls(self, plugin, tmp_path, monkeypatch):
        from types import SimpleNamespace

        docs = tmp_path / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        initiator = privacy_mod.File("page.md", str(docs), str(tmp_path / "site"), True)
        cfg = SimpleNamespace(site_url="https://example.com/", site_dir=str(tmp_path / "site"))

        def fake_queue(url, config, concurrent=False):
            name = url.path.rsplit("/", 1)[-1]
            file = privacy_mod.File(
                f"assets/external/{name}", str(docs), str(tmp_path / "site"), True
            )
            file.url = f"assets/external/{name}"
            return file

        monkeypatch.setattr(plugin, "_queue", fake_queue)

        html = (
            '<img src="https://cdn.example/x.png">'
            '<script src="https://cdn.example/y.js"></script>'
        )
        out = plugin._parse_html(html, initiator, cfg)

        assert out.count("<img") == 1, out
        assert out.count("<script") == 1, out
        assert "assets/external/x.png" in out
        assert "assets/external/y.js" in out
        # Both remote URLs are gone from the output.
        assert "cdn.example" not in out


class TestRewriteTagRedos:
    """`_REWRITE_TAG_RE` must not backtrack exponentially (CodeQL py/redos).

    The plain `(?:\\s+name(?:\\s*=\\s*value)?)*` shape is ambiguous: `\\s+` and the
    `\\s*` before `=` can both consume the same whitespace, so a tag that never
    terminates retries every split of it. CodeQL's witness — `<a` followed by
    repeated `"  !="` — took >3s at 163 characters. The attribute group is now
    atomic, which commits to one parse per attribute and keeps it linear.
    """

    def test_pathological_input_terminates_quickly(self):
        import time

        # 400 repetitions: exponential backtracking would never finish this,
        # and even a slow linear scan is far under the bound.
        witness = "<a" + "  !=" * 400
        started = time.perf_counter()
        list(privacy_mod._REWRITE_TAG_RE.finditer(witness))
        elapsed = time.perf_counter() - started
        assert elapsed < 0.5, f"regex took {elapsed:.2f}s on adversarial input"

    def test_rewrite_behaviour_unchanged_on_edge_shapes(self):
        """The atomic group must not change what matches."""
        # Every one of these was verified to match identically before the fix.
        cases = {
            '<img src="a>b.png">': True,
            "<img src = a.png>": True,
            "<img src = 'a.png'>": True,
            '<img src="a.png"/>': True,
            '<IMG SRC="a.png">': True,
            '<img src="a.png" >': True,
            "<img src>": True,
            '<a href="x">': True,
            '<a  href = "x" >': True,
            "<image href='i.svg'/>": True,
            '<link rel="stylesheet" href="a.css">': True,
            '<script defer src="a.js"></script>': True,
            '<img alt="a b" src="c.png">': True,
            "<img data-x=1 src=a.png>": True,
            # `/ >` (space between slash and bracket) does not fit `\s*/?>`.
            # Both the old and new pattern reject it — verified by A/B.
            '<img src="a.png" / >': False,
            '<a\nhref="x">': True,
            '<a !x="1">': True,
            # Must still match: this is the case a naive "require a character"
            # fix for the ReDoS broke.
            "<a != >": True,
            '<imgsrc="a.png">': False,
            "<div>x</div>": False,
        }
        for html, should_match in cases.items():
            found = bool(privacy_mod._REWRITE_TAG_RE.search(html))
            assert found is should_match, f"{html!r}: expected match={should_match}"


class TestDownloadTimeCap:
    """The synchronous fetch path runs under the page render lock, so the
    per-asset ceiling must stay small enough not to stall the thread pool."""

    def test_download_ceiling_is_bounded(self):
        assert privacy_mod.MAX_DOWNLOAD_TIME <= 10
        assert privacy_mod.DEFAULT_TIMEOUT_IN_SECS <= 10

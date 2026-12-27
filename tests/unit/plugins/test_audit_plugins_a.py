"""Regression tests for audited plugin bugs (search, minify, i18n, social)."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from docsforge.core.i18n import I18nPlugin
from docsforge.core.minify import MinifyPlugin
from docsforge.core.minify import minify as minify_backend
from docsforge.core.search import Parser, SearchIndex, SearchPlugin
from docsforge.core.social import SocialPlugin
from docsforge.exceptions import PluginError

ROBOTO_PATH = "/usr/share/fonts/truetype/lato/Lato-Regular.ttf"


def _full_search_config():
    return {
        "lang": ["en"],
        "separator": " ",
        "pipeline": ["stemmer", "stopWordFilter", "trimmer"],
        "fields": {},
    }


class TestSearchFixes:
    def test_data_search_attrs_not_stripped_from_html(self, tmp_path):
        plugin = SearchPlugin()
        plugin.load_config({})
        page = SimpleNamespace(
            content='<p data-search-exclude="true" data-search-foo="bar">hi</p>',
            file=SimpleNamespace(src_uri="a.md", i18n_locale=None),
            url="a/",
            title="A",
            toc=[],
            meta={},
        )
        plugin.search_index = SearchIndex(**_full_search_config())
        context = {}
        plugin.on_page_context(context, page=page, config=SimpleNamespace(), nav=None)
        assert page.content == '<p data-search-exclude="true" data-search-foo="bar">hi</p>'
        assert context["search_index_url"] == "search/search_index.json"

    def test_deleted_page_removed_from_incremental_marz(self, tmp_path):
        docs_dir = tmp_path / "docs"
        site_dir = tmp_path / "site"
        docs_dir.mkdir()
        (docs_dir / "keep.md").write_text("# Keep\n", encoding="utf-8")
        (site_dir / "search").mkdir(parents=True)

        plugin = SearchPlugin()
        plugin.load_config({})
        index = SearchIndex(**_full_search_config())
        plugin.search_index = index

        keep_entries = [{"location": "keep/", "title": "Keep", "text": "apple orchard"}]
        gone_entries = [{"location": "gone/", "title": "Gone", "text": "zqxwvunicorn grove"}]
        plugin._entries_cache = {"": {"keep.md": keep_entries, "gone.md": gone_entries}}
        index.entries = keep_entries + gone_entries
        marz_path = site_dir / "search" / "search_index.marz"
        marz_path.write_bytes(index.generate_marz_index())

        import marz

        before = marz.Index.from_bytes(marz_path.read_bytes())
        assert before.search("zqxwvunicorn")
        assert before.document_count == 2

        # Second build: gone.md was deleted before any page was indexed.
        (docs_dir / "gone.md").unlink(missing_ok=True)
        (site_dir / "search" / "search_index.marz").parent.mkdir(parents=True, exist_ok=True)
        config = SimpleNamespace(docs_dir=str(docs_dir), site_dir=str(site_dir))
        plugin._prepare_index_entries(index, "", config)
        out = plugin._build_marz_for_locale(index, "", str(marz_path))
        after = marz.Index.from_bytes(out)
        assert after.search("zqxwvunicorn") == []
        assert after.document_count == 1
        assert after.search("apple")

    def test_parser_skips_and_implicit_endtags(self):
        p = Parser()
        p.feed(
            "<h1>Title</h1>"
            "<div data-search-exclude><p>secret</p><script>var x = 1;</script></div>"
            "<div class='linenodiv'><p>1</p></div>"
            "<p>first<p>second<div>block</div><ul><li>one<li>two</ul>"
            "<p>three</p>"
        )
        p.close()
        assert p._skip_count == 0
        assert p.context == []
        all_text = " ".join("".join(s.title) + " " + "".join(s.text) for s in p.data)
        assert "Title" in all_text
        assert "first" in all_text and "second" in all_text and "three" in all_text
        assert "secret" not in all_text and "var x" not in all_text and not p._is_skipped()

    def test_parser_mismatched_endtags_keep_skip_balanced(self):
        p = Parser()
        p.feed("<script><div>ignored</div></script><p data-search-exclude>bad</p><p>good</p>")
        p.close()
        assert p._skip_count == 0
        text = " ".join("".join(s.title) + " " + "".join(s.text) for s in p.data)
        assert "good" in text and "bad" not in text and "ignored" not in text

    def test_parser_unclosed_paragraphs_benchmark(self):
        html = "<h1>T</h1>" + "<p>hello world " * 4000
        t0 = time.perf_counter()
        p = Parser()
        p.feed(html)
        p.close()
        elapsed = time.perf_counter() - t0
        assert elapsed < 2.0, f"Parser took {elapsed:.3f}s"
        assert len(p.context) <= 2


class TestMinifyFixes:
    def test_svg_script_left_unminified(self):
        plugin = MinifyPlugin()
        html = "<div>\n  <!-- c -->\n  <svg><script>if (a < b && c > d) { x(); }</script></svg>\n  <p>hi</p>\n</div>"
        assert plugin._minify_html_page(html) == html
        math = "<math><script>1 < 2</script></math>"
        assert plugin._minify_html_page(math) == math

    def test_inline_whitespace_pre_preserved(self):
        if minify_backend is None:
            pytest.skip("minify-go unavailable")
        plugin = MinifyPlugin()
        html = (
            '<div class="x" style="color:red; white-space:pre-wrap">  a  b \n  c </div>'
            "<div style=white-space:pre>  d  e </div>"
            "<p>normal   text</p>"
        )
        out = plugin._minify_html_page(html)
        assert "  a  b \n  c " in out
        assert "  d  e " in out
        assert "normal text" in out


class TestI18nFixes:
    def test_fix_titles_once_and_fast_lookup(self, monkeypatch):
        from docsforge.files import File, InclusionLevel
        from docsforge.nav import Navigation, Page

        plugin = I18nPlugin()
        plugin.load_config({"languages": [
            {"locale": "en", "name": "English", "default": True},
            {"locale": "zh", "name": "中文"},
        ]})
        plugin.on_config({})
        f = File("index.md", "docs", "site", True)
        f.dest_uri, f.url, f.inclusion = "index.html", "./", InclusionLevel.INCLUDED
        page = Page("Home", f, {"site_url": "https://example.com/docs/"})
        nav = Navigation([], [page])
        plugin.on_nav(nav, config={"site_url": "https://example.com/docs/"}, files=[])

        calls = []
        orig = plugin._fix_locale_nav_titles

        def counting(*args, **kwargs):
            calls.append(1)
            return orig(*args, **kwargs)

        monkeypatch.setattr(plugin, "_fix_locale_nav_titles", counting)
        for _ in range(5):
            ctx = {"nav": nav}
            cfg = {"site_url": "https://example.com/docs/", "extra": {}}
            plugin.on_page_context(ctx, page=page, config=cfg, nav=nav)
            assert ctx["nav"] is nav
        assert len(calls) == 1

        # Rebuilding nav resets the guard and lookup cache.
        nav2 = Navigation([], [Page("Home2", f, {})])
        plugin.on_nav(nav2, config={"site_url": "https://example.com/docs/"}, files=[])
        ctx = {"nav": nav2}
        plugin.on_page_context(ctx, page=page, config={"site_url": "https://example.com/docs/", "extra": {}}, nav=nav2)
        assert len(calls) == 2


class TestSocialFixes:
    @pytest.fixture(autouse=True)
    def _pillow(self):
        pytest.importorskip("PIL", reason="social plugin rendering tests need pillow")
        self.Image = __import__("PIL.Image", fromlist=["Image"])

    def _configured_plugin(self, tmp_path, **extra):
        plugin = SocialPlugin()
        cfg = {"cache_dir": str(tmp_path / "cache"), **extra}
        errors, _ = plugin.load_config(cfg)
        assert not errors
        plugin.is_serve = False
        global_cfg = SimpleNamespace(
            concurrency=1,
            config_file_path=str(tmp_path / "docsforge.yml"),
            site_url="https://example.com/",
            site_dir=str(tmp_path / "site"),
        )
        plugin.on_config(global_cfg)
        return plugin

    def test_restore_missing_cards_respects_cards_dir(self, tmp_path):
        plugin = self._configured_plugin(tmp_path, cards=False)
        cache_dir = Path(plugin.config.cache_dir)
        cards_root = cache_dir / plugin.config.cards_dir
        cached = cards_root / "sub" / "page.png"
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"png")
        site_dir = tmp_path / "site"
        plugin._restore_missing_cards(SimpleNamespace(site_dir=str(site_dir)))
        expected = site_dir / plugin.config.cards_dir / "sub" / "page.png"
        assert expected.read_bytes() == b"png"
        assert not (site_dir / "sub" / "page.png").exists()
        plugin.on_shutdown()

    def test_absolute_cache_dir_created_with_cards_false(self, tmp_path):
        cache = tmp_path / "abs" / "nested" / "cache"
        plugin = self._configured_plugin(tmp_path, cache_dir=str(cache), cards=False)
        assert cache.is_dir()
        plugin.on_shutdown()

    def test_config_override_none_or_scalar(self, tmp_path):
        plugin = self._configured_plugin(tmp_path)
        page = SimpleNamespace(meta={"social": {"cards_layout_options": None}})
        merged = plugin._config("cards_layout_options", page)
        assert merged == dict(plugin.config["cards_layout_options"])
        page.meta["social"]["cards_layout_options"] = "bad"
        merged = plugin._config("cards_layout_options", page)
        assert isinstance(merged, dict)
        plugin.on_shutdown()

    def test_card_path_no_collision(self, tmp_path, monkeypatch):
        from docsforge.files import File
        from docsforge.pages import Page

        for directory_urls in (True, False):
            plugin = self._configured_plugin(tmp_path, cards=False)
            monkeypatch.setattr(
                plugin, "_resolve_layout",
                lambda *a, **k: (SimpleNamespace(layers=[], size=SimpleNamespace(width=10, height=10)), []),
            )
            captured = []
            orig_path_to_file = plugin._path_to_file
            plugin.manifest.clear()
            plugin.card_layer_pool_jobs = {}
            monkeypatch.setattr("docsforge.core.social._digest", lambda *a, **k: "abc")

            def make_file(p, c, _orig=orig_path_to_file, _cap=captured, _plg=plugin):
                _cap.append(p)
                res = _orig(p, c)
                res.abs_src_path = str(tmp_path / "existing.png")
                Path(res.abs_src_path).write_bytes(b"")
                _plg.manifest[res.url] = "abc"
                return res

            monkeypatch.setattr(plugin, "_path_to_file", make_file)
            config = SimpleNamespace(use_directory_urls=directory_urls, site_dir=str(tmp_path / "site"))
            names = ["foo.html.md", "foo.png.md"] if not directory_urls else ["x/index.html/y.md", "x.png/y.md"]
            for name in names:
                f = File(name, str(tmp_path / "docs"), str(tmp_path / "site"), directory_urls)
                page = Page("T", f, {})
                plugin._generate("default", page, config)
            assert len(captured) == 2 and len(set(captured)) == 2, captured
            plugin.on_shutdown()

    def test_invalid_icon_and_typography_color_raise_plugin_error(self, tmp_path, caplog):
        from concurrent.futures import Future

        plugin = self._configured_plugin(tmp_path)
        plugin._resolve_icon = lambda name, config: '<svg viewBox="0 0 24 24"></svg>'

        icon_layer = SimpleNamespace(icon=SimpleNamespace(value="material/home", color="not-a-color"))
        with pytest.raises(PluginError, match="Invalid color"):
            plugin._render_icon(icon_layer, self.Image.new("RGBA", (32, 32)), SimpleNamespace())

        t_layer = SimpleNamespace(typography=SimpleNamespace(content="Hello", color="also-bad"))
        with pytest.raises(PluginError, match="Invalid color"):
            plugin._render_typography(t_layer, self.Image.new("RGBA", (320, 120)))

        # With log: true, a PluginError from a card future is logged as warning.
        fut = Future()
        fut.set_exception(PluginError("Invalid color 'x' in option 'icon_color'"))
        page = SimpleNamespace(file=SimpleNamespace(src_uri="a.md"))
        plugin.card_pool_jobs = {"a.md": fut}
        plugin.config.log = True
        plugin._is_excluded = lambda p: False
        with caplog.at_level(logging.WARNING, logger="docsforge.social"):
            assert plugin.on_post_page(None, page=page, config=SimpleNamespace()) is None
        assert "Invalid color" in caplog.text
        plugin.on_shutdown()

    def test_shrink_overflow_binary_search_benchmark(self, tmp_path, monkeypatch):
        plugin = self._configured_plugin(tmp_path)

        def _layer(content):
            return SimpleNamespace(
                size=SimpleNamespace(width=800, height=120),
                typography=SimpleNamespace(
                    content=content,
                    overflow="shrink",
                    color="#ffffff",
                    align="start top",
                    line=SimpleNamespace(amount=2, height=1.4),
                    font=SimpleNamespace(family="Lato", variant="", style="Regular"),
                ),
            )

        monkeypatch.setattr(plugin, "_resolve_font", lambda *a, **k: ROBOTO_PATH)
        layer = _layer(" ".join(["a"] * 2000))

        t0 = time.perf_counter()
        out = plugin._render_typography(layer, self.Image.new("RGBA", (800, 120)))
        elapsed = time.perf_counter() - t0
        assert isinstance(out, self.Image.Image)
        # Generous ceiling against CI/load variance; the old linear recursion took ~40s.
        assert elapsed < 8.0, f"shrink overflow took {elapsed:.3f}s"
        # Short titles render quickly at the default (unshrunk) size.
        short = _layer("Short title")
        t0 = time.perf_counter()
        plugin._render_typography(short, self.Image.new("RGBA", (800, 120)))
        short_elapsed = time.perf_counter() - t0
        assert short_elapsed < 0.5
        plugin.on_shutdown()

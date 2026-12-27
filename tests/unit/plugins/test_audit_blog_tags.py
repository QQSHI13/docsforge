"""Regression tests for verified blog and tags plugin bugs (real builds)."""
from __future__ import annotations

import html
import re
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin, urlparse

import pytest

from docsforge.build import build
from docsforge.config_base import load_config
from docsforge.core.blog import BlogPlugin, Post
from docsforge.core.tags import (
    Listing,
    ListingConfig,
    ListingManager,
    Mapping,
    Tag,
    TagsConfig,
)
from docsforge.exceptions import Abort, PluginError
from docsforge.files import File
from docsforge.toc import AnchorLink, TableOfContents


def _build_site(root: Path, monkeypatch: pytest.MonkeyPatch, docsforge_yml: str) -> Path:
    (root / "docsforge.yml").write_text(textwrap.dedent(docsforge_yml), encoding="utf-8")
    monkeypatch.chdir(root)
    cfg = load_config(config_file=str(root / "docsforge.yml"))
    cfg.plugins.on_startup(command="build", dirty=True)
    try:
        build(cfg, dirty=True)
    finally:
        cfg.plugins.on_shutdown()
    return root / "site"


def _write_post(
    root: Path,
    name: str,
    *,
    date: str = "2024-01-01",
    extra_fm: str = "",
    body: str = "# Section\n\nIntro text.\n\n<!-- more -->\n\nBody.\n",
) -> None:
    path = root / "docs" / "blog" / "posts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ndate: {date}\n{extra_fm}\n---\n\n{body}", encoding="utf-8")


BLOG_YML = """
    site_name: T
    site_url: https://example.com/
    privacy: false
    plugins:
      - blog:
          post_url_format: "{slug}"
          pagination_per_page: 10
          authors: false
    theme:
      name: material
"""


class TestBlogRealBuilds:
    def test_excerpt_links_pagination_and_frontmatter(self, tmp_path, monkeypatch):
        root = tmp_path / "proj"
        (root / "docs").mkdir(parents=True)
        (root / "docs/index.md").write_text("# Home\n")
        body = (
            "# Sec\n\n[first](#sec) and [second](#sec) links.\n\n"
            "<!-- more -->\n\nBody text.\n"
        )
        _write_post(
            root,
            "special.md",
            date="2024-01-25",
            extra_fm='title: 123\nhide: toc\ncategories: ["C++"]',
            body=body,
        )
        _write_post(
            root,
            "nullhide.md",
            date="2024-01-24",
            extra_fm='hide:\ntitle: Null hide\ncategories: ["C"]',
        )
        for i in range(23):
            _write_post(
                root,
                f"p{i:02d}.md",
                date=f"2024-01-{i + 1:02d}",
                extra_fm=f"title: Post {i}",
            )

        site = _build_site(root, monkeypatch, BLOG_YML)

        # Numeric title -> slug `123`; `hide: toc` and `hide:` (null) both build
        special_dir = site / "blog/123"
        assert special_dir.is_dir()
        special_html = (special_dir / "index.html").read_text(encoding="utf-8")
        assert 'data-md-component="toc"' not in special_html

        # Excerpt links on blog index: headline/first anchor -> post URL,
        # subsequent anchor links -> post URL + #sec, resolved via urljoin
        index_html = (site / "blog/index.html").read_text(encoding="utf-8")
        hrefs = re.findall(r'<a[^>]+href="([^"]+)"', index_html)
        resolved = {urljoin("https://example.com/blog/", h) for h in hrefs}
        assert "https://example.com/blog/123/" in resolved
        assert "https://example.com/blog/123/#sec" in resolved

        # 25 posts / 10 per page = 3 pages, pager HTML is real unescaped <a> tags
        assert not (site / "blog/page/4/index.html").exists()
        for rel in ("blog/index.html", "blog/page/2/index.html", "blog/page/3/index.html"):
            page_html = (site / rel).read_text(encoding="utf-8")
            nav = re.search(r'<nav class="md-pagination">(.*?)</nav>', page_html, re.DOTALL)
            assert nav, f"pager missing on {rel}"
            assert "&lt;a" not in nav.group(1)
            assert 'class="md-pagination__link"' in nav.group(1)

        p2 = (site / "blog/page/2/index.html").read_text(encoding="utf-8")
        nav2 = re.search(r'<nav class="md-pagination">(.*?)</nav>', p2, re.DOTALL).group(1)
        hrefs2 = re.findall(r'href="([^"]+)"', nav2)
        resolved2 = {urljoin("https://example.com/blog/page/2/", h) for h in hrefs2}
        assert "https://example.com/blog/" in resolved2
        assert "https://example.com/blog/page/3/" in resolved2

    def test_category_slug_collision_and_cross_type_post_slugs(self, tmp_path, monkeypatch):
        root = tmp_path / "proj"
        (root / "docs").mkdir(parents=True)
        (root / "docs/index.md").write_text("# Home\n")
        _write_post(root, "a.md", extra_fm='categories: ["C++"]\ntitle: AlphaPost')
        _write_post(root, "b.md", extra_fm='categories: ["C"]\ntitle: BetaPost')
        _write_post(
            root, "c.md", extra_fm='categories: ["C"]\nslug: category/c\ntitle: GammaPost'
        )
        _write_post(root, "d.md", extra_fm="slug: index\ntitle: DeltaPost")

        site = _build_site(root, monkeypatch, BLOG_YML)

        cat_dirs = sorted(
            p for p in (site / "blog/category").iterdir() if (p / "index.html").is_file()
        )
        assert [p.name for p in cat_dirs] == ["c", "c-2"]
        c_html = (site / "blog/category/c/index.html").read_text(encoding="utf-8")
        c2_html = (site / "blog/category/c-2/index.html").read_text(encoding="utf-8")
        # Same category C reuses its path for both C posts; C++ has its own page.
        # Whichever slug (`c` or `c-2`) C claimed, the two C posts are together
        # and never mixed with C++'s post.
        c_only = next(h for h in (c_html, c2_html) if 'href="../../betapost/"' in h)
        cpp_only = next(h for h in (c_html, c2_html) if 'href="../../alphapost/"' in h)
        assert 'href="../../c-2/"' in c_only and 'href="../../alphapost/"' not in c_only
        assert 'href="../../betapost/"' not in cpp_only and 'href="../../c-2/"' not in cpp_only

        # `slug: index` post moved aside so blog index stays the blog view
        assert 'class="md-pagination"' in (site / "blog/index.html").read_text(encoding="utf-8")
        index_2 = (site / "blog/index-2/index.html").read_text(encoding="utf-8")
        assert 'id="section"' in index_2 or "Section" in index_2

        # GammaPost claimed slug `category/c`, relocated outside reserved
        # category/ prefix so both category view and post standalone page exist.
        gamma_post = (site / "blog/c-2/index.html").read_text(encoding="utf-8")
        assert 'id="section"' in gamma_post

    def test_scalar_front_matter_raises_plugin_error(self, tmp_path):
        docs = tmp_path / "docs"
        post_path = docs / "blog/posts/bad.md"
        post_path.parent.mkdir(parents=True)
        post_path.write_text("---\njust a scalar\n---\n\n# Bad\n", encoding="utf-8")
        file = File("blog/posts/bad.md", str(docs), str(tmp_path / "site"), True)
        plugin = BlogPlugin()
        plugin.load_config({})
        config = SimpleNamespace(
            docs_dir=str(docs),
            plugins=plugin.config,
            get=lambda *_a: None,
        )
        # Minimal config mapping for Page.__init__ -> read_source is no-op
        class _Cfg(dict):
            def __getattr__(self, k):
                return self[k]

        config = _Cfg(
            docs_dir=str(docs),
            site_dir=str(tmp_path / "site"),
            site_url="https://example.com/",
            use_directory_urls=True,
            plugins={},
        )
        with pytest.raises(PluginError, match=r"blog/posts/bad\.md"):
            Post(file, config)

        # Also surfaced as build failure (BuildError / Abort) in a real build
        (docs / "index.md").write_text("# Home\n")
        (post_path.parent / "ok.md").write_text("---\ndate: 2024-01-01\n---\n# Ok\n")
        root = tmp_path / "proj"
        root.mkdir()
        import shutil
        shutil.move(str(docs), str(root / "docs"))
        cfg_text = BLOG_YML
        (root / "docsforge.yml").write_text(textwrap.dedent(cfg_text))
        cfg = load_config(config_file=str(root / "docsforge.yml"))
        with pytest.raises((Abort, PluginError)):
            from docsforge.build import build as _b
            cfg.plugins.on_startup(command="build", dirty=True)
            try:
                _b(cfg, dirty=True)
            finally:
                cfg.plugins.on_shutdown()


class TestTagsAnchorConsistency:
    def test_tag_links_match_heading_ids_and_punctuation_fallback(self, tmp_path, monkeypatch):
        root = tmp_path / "proj"
        (root / "docs").mkdir(parents=True)
        (root / "docs/index.md").write_text("# Home\n")
        (root / "docs/a.md").write_text('---\ntags: ["C", "C++", "!!!"]\n---\n# A\n')
        (root / "docs/tags.md").write_text(
            "# Tags\n\n<!-- material/tags -->\n\n<!-- material/tags -->\n"
        )

        site = _build_site(
            root,
            monkeypatch,
            """
            site_name: T
            site_url: https://example.com/
            privacy: false
            plugins:
              - tags
            theme:
              name: material
            """,
        )
        tags_html = (site / "tags/index.html").read_text(encoding="utf-8")
        ids = re.findall(r'<h\d[^>]*id="([^"]+)"', tags_html)
        non_injection_ids = [i for i in ids if ":" not in i and not i.startswith("tags")]
        assert len(non_injection_ids) == len(set(non_injection_ids))
        assert "C" in non_injection_ids
        assert "C-2" in non_injection_ids or "C-3" in non_injection_ids

        a_html = (site / "a/index.html").read_text(encoding="utf-8")
        links = re.findall(r'<a href="([^"]*tags/#[^"]+)"', a_html)
        assert links, "expected tag links to listing anchors"
        for link in links:
            frag = urlparse(html.unescape(link)).fragment
            assert frag
            assert f'id="{frag}"' in tags_html

    def test_listing_manager_links_use_populated_anchor_ids(self):

        listing_id = "page.md:0-10"
        toc_anchor = AnchorLink("listing", f"{listing_id}/slug", 6)
        page = SimpleNamespace(
            url="page/",
            title="Page",
            content=f'<h6 id="{listing_id}/slug"></h6>',
            toc=TableOfContents([toc_anchor]),
            file=SimpleNamespace(src_uri="page.md", abs_src_path="/docs/page.md"),
        )
        manager = ListingManager(TagsConfig())
        listing = Listing(page, listing_id, ListingConfig())
        manager.data.add(listing)
        mapping = Mapping(page, tags=[Tag("C"), Tag("C++"), Tag("!!!")])

        def render(_page, _name, **kwargs):
            if "listing" in kwargs:
                return kwargs["listing"].content
            return ""

        manager.populate(listing, [mapping], SimpleNamespace(render=render))
        refs = list(manager & mapping)
        by_name = {ref.name: ref.url for ref in refs}
        frag = {name: urlparse(url).fragment for name, url in by_name.items()}
        assert frag["C"] != frag["C++"]
        assert frag["!!!"].startswith("tag-")
        for url in by_name.values():
            assert f'id="{urlparse(url).fragment}"' in page.content


class TestClaimPathPerformance:
    def test_claim_path_2000_same_slug_is_linear(self, caplog):
        import logging

        plugin = BlogPlugin()
        plugin.load_config({})
        plugin._claimed_paths = {}
        plugin._next_suffix = {}
        post = SimpleNamespace(file=SimpleNamespace(src_uri="blog/posts/x.md"))

        assert plugin._claim_path("blog/hello.md", post) == "blog/hello.md"
        assert plugin._claim_path("blog/hello.md", post) == "blog/hello.md"

        # Measure path resolution itself, not pytest's log capture of 2000 warnings
        caplog.set_level(logging.CRITICAL)
        start = time.perf_counter()
        paths = [
            plugin._claim_path(
                "blog/same.md", SimpleNamespace(file=SimpleNamespace(src_uri=f"p{i}.md"))
            )
            for i in range(2000)
        ]
        elapsed = time.perf_counter() - start
        assert elapsed < 1.0, f"_claim_path took {elapsed:.3f}s for 2000 calls"
        assert len(set(paths)) == 2000
        assert paths[0] == "blog/same.md"
        assert paths[-1] == "blog/same-2000.md"

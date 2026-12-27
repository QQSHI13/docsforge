"""Regression tests for audit fixes in cache/files/nav/pages/asset/livereload/serve."""

from __future__ import annotations

import contextlib
import os
import textwrap
from pathlib import Path
from unittest.mock import Mock

from docsforge import build as build_mod
from docsforge.asset_optimizer import (
    cleanup_unused_assets,
    optimize_assets,
    remove_source_maps,
    remove_unused_font_formats,
)
from docsforge.cache import BuildPlanner, CacheManager, FileHasher
from docsforge.config_base import load_config
from docsforge.files import File, Files, InclusionLevel, get_files
from docsforge.livereload import LiveReloadServer
from docsforge.nav import Section, _data_to_navigation
from docsforge.pages import Page, _RawHTMLPreprocessor, _RelativePathTreeprocessor


def _cfg_file(tmp_path: Path, extra: str = "") -> Path:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "index.md").write_text("# Home\n")
    p = tmp_path / "docsforge.yml"
    p.write_text(
        "site_name: T\ndocs_dir: docs\nsite_dir: site\nprivacy: false\n" + textwrap.dedent(extra)
    )
    return p


def _planner(tmp_path: Path) -> BuildPlanner:
    return BuildPlanner(CacheManager(tmp_path / ".cache"), FileHasher())


class TestOrphanExclusionsAndUrlSwitch:
    def test_find_orphaned_with_known_dest_uris_removes_excluded_and_stale_html(self, tmp_path):
        docs = tmp_path / "docs"
        site = tmp_path / "site"
        (site / "excluded").mkdir(parents=True)
        (site / "kept").mkdir()
        (docs / "excluded").mkdir(parents=True)
        (docs / "excluded" / "page.md").write_text("x")
        (docs / "kept.md").write_text("k")
        (site / "excluded" / "index.html").write_text("excluded")
        (site / "kept" / "index.html").write_text("kept")
        (site / "kept.html").write_text("stale non-dir url")

        p = _planner(tmp_path)
        orphans = p.find_orphaned_outputs(
            docs, site, known_dest_uris={"kept/index.html"}
        )
        rels = {o.relative_to(site).as_posix() for o in orphans}
        assert rels == {"excluded/index.html", "kept.html"}

    def test_collect_files_and_nav_excludes_excluded_and_switches_urls(self, tmp_path, monkeypatch):
        cfg_path = _cfg_file(tmp_path, "exclude_docs: |\n  excluded.md\n")
        docs = tmp_path / "docs"
        (docs / "excluded.md").write_text("# Excluded\n")
        (docs / "plain.md").write_text("# Plain\n")
        site = tmp_path / "site"
        # Stale leftovers from a prior non-excluded, use_directory_urls: false build.
        (site / "excluded" ).mkdir(parents=True)
        (site / "excluded" / "index.html").write_text("old")
        (site / "plain.html").write_text("old non-dir")
        monkeypatch.chdir(tmp_path)
        cfg = load_config(config_file=str(cfg_path))
        planner = _planner(tmp_path)
        planner.cache.get_sources = Mock(return_value=[])
        inclusion = InclusionLevel.is_included
        env = Mock()
        env.list_templates = Mock(return_value=[])
        cfg.theme.get_env = Mock(return_value=env)
        monkeypatch.setattr("docsforge.build.get_navigation", lambda files, cfg: Mock())
        monkeypatch.setattr("docsforge.build._ensure_nav_titles", lambda *a, **k: None)
        monkeypatch.setattr("docsforge.build._seed_cached_titles", lambda *a, **k: None)
        monkeypatch.setattr("docsforge.build._nav_signature", lambda *a: "sig")

        planner.should_scan_orphans = Mock(return_value=True)
        build_mod._collect_files_and_nav(cfg, planner, inclusion)
        assert not (site / "excluded").exists() or not (site / "excluded" / "index.html").exists()
        assert not (site / "plain.html").exists()


class TestNavChildrenShapes:
    def test_explicit_and_shorthand_dict_children_become_lists(self, tmp_path):
        cfg = load_config(config_file=str(_cfg_file(tmp_path)))
        f = File("index.md", cfg.docs_dir, cfg.site_dir, True)
        Page(None, f, cfg)
        files = Files([f])

        # Direct helper checks for both sites.
        s1 = _data_to_navigation({"title": "S", "children": {"title": "Home", "path": "index.md"}}, files, cfg)
        assert isinstance(s1, Section) and isinstance(s1.children, list) and len(s1.children) == 1
        s2 = _data_to_navigation({"Outer": {"title": "Inner", "path": "index.md"}}, files, cfg)
        assert isinstance(s2[0], Section) and isinstance(s2[0].children, list) and len(s2[0].children) == 1


class TestFilesConflictsAndSymlinks:
    def test_included_wins_over_excluded_conflict(self, tmp_path, monkeypatch):
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "foo.md").write_text("foo")
        (tmp_path / "docs" / "foo").mkdir()
        (tmp_path / "docs" / "foo" / "index.md").write_text("foo index")
        cfg_p = _cfg_file(tmp_path, "exclude_docs: |\n  foo.md\n")
        monkeypatch.chdir(tmp_path)
        cfg = load_config(config_file=str(cfg_p))
        files = get_files(cfg)
        uris = {f.src_uri for f in files}
        assert "foo/index.md" in uris and "foo.md" not in uris

    def test_two_symlinks_to_same_target_both_walked_and_outside_pruned(self, tmp_path, monkeypatch, caplog):
        docs = tmp_path / "docs"
        (docs / "real").mkdir(parents=True)
        (docs / "real" / "page.md").write_text("# real")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("secret")
        os.symlink(docs / "real", docs / "link1")
        os.symlink(docs / "real", docs / "link2")
        os.symlink(outside, docs / "escape")
        # Symlink cycle pointing back to an ancestor.
        os.symlink(docs, docs / "real" / "loop")

        cfg_p = _cfg_file(tmp_path)
        monkeypatch.chdir(tmp_path)
        cfg = load_config(config_file=str(cfg_p))
        files = get_files(cfg)
        uris = {f.src_uri for f in files}
        assert "link1/page.md" in uris and "link2/page.md" in uris
        assert not any("escape" in u for u in uris)


class TestPagesUrlAnchorCodeMask:
    def test_data_scheme_preserved_and_encoded_anchor_decoded(self, tmp_path):
        cfg = load_config(config_file=str(_cfg_file(tmp_path)))
        target = File("target.md", cfg.docs_dir, cfg.site_dir, True)
        src = File("page.md", cfg.docs_dir, cfg.site_dir, True)
        Page(None, src, cfg)

        class FakeFiles:
            def get_file_from_path(self, path):
                return target if path == "target.md" else None

        proc = _RelativePathTreeprocessor(src, FakeFiles(), cfg)
        assert proc.path_to_url("data:image/png;base64,abc") == "data:image/png;base64,abc"
        proc.path_to_url("target.md#hello%20world")
        anchors = proc.links_to_anchors[target]
        assert "hello world" in anchors
        assert next(iter(anchors.values())) == "target.md#hello%20world"

    def test_indented_code_html_not_counted_as_anchor_but_real_html_is(self, tmp_path):
        raw = _RawHTMLPreprocessor()
        text = 'Example:\n\n    <span id="fake-anchor">code</span>\n\n<span id="real-anchor">hi</span>\n'
        raw.run(text.splitlines())
        assert "real-anchor" in raw.present_anchor_ids
        assert "fake-anchor" not in raw.present_anchor_ids


class TestAssetOptimizerProtections:
    def test_anchor_download_and_protected_paths_kept(self, tmp_path):
        site = tmp_path / "site"
        (site / "assets" / "images").mkdir(parents=True)
        (site / "assets" / "images" / "linked.png").write_bytes(b"png")
        (site / "assets" / "images" / "js-only.png").write_bytes(b"png")
        (site / "assets" / "images" / "truly-unused.png").write_bytes(b"png")
        (site / "index.html").write_text('<a href="assets/images/linked.png" download>dl</a>')

        optimize_assets(str(site), protected_paths={"assets/images/js-only.png"})
        assert (site / "assets" / "images" / "linked.png").exists()
        assert (site / "assets" / "images" / "js-only.png").exists()
        assert not (site / "assets" / "images" / "truly-unused.png").exists()

    def test_relative_dotdot_reference_normalized_exact_lookup(self, tmp_path):
        site = tmp_path / "site"
        (site / "sub").mkdir(parents=True)
        (site / "assets" / "images").mkdir(parents=True)
        (site / "assets" / "images" / "photo.png").write_bytes(b"x")
        (site / "sub" / "page.html").write_text('<img src="../assets/images/photo.png">')
        cleanup_unused_assets(str(site))
        assert (site / "assets" / "images" / "photo.png").exists()

    def test_svg_in_fonts_dir_and_user_data_map_survive(self, tmp_path):
        site = tmp_path / "site"
        (site / "fonts").mkdir(parents=True)
        (site / "fonts" / "icon.svg").write_text("<svg/>")
        (site / "fonts" / "old.ttf").write_bytes(b"ttf")
        (site / "assets").mkdir()
        (site / "assets" / "app.js.map").write_text("{}")
        (site / "assets" / "app.js").write_text("console.log(1)\n//# sourceMappingURL=app.js.map\n")
        (site / "assets" / "user-data.map").write_text('{"user": 1}')
        (site / "index.html").write_text("<html></html>")

        remove_unused_font_formats(str(site))
        assert (site / "fonts" / "icon.svg").exists()
        assert not (site / "fonts" / "old.ttf").exists()

        remove_source_maps(str(site))
        assert not (site / "assets" / "app.js.map").exists()
        assert (site / "assets" / "user-data.map").exists()


class TestLivereloadHostAndServeConfig:
    def test_non_local_host_rejected_local_allowed(self, tmp_path):
        (tmp_path / "index.html").write_text("ok")
        srv = LiveReloadServer(builder=lambda: None, host="127.0.0.1", port=0, root=str(tmp_path))
        try:
            statuses = []
            env = {"PATH_INFO": "/index.html", "HTTP_HOST": "evil.attacker.example"}
            body = srv._serve_request(env, lambda s, h: statuses.append(s))
            assert statuses[0].startswith("403") and body

            for host in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000", "127.0.0.1"):
                statuses.clear()
                env["HTTP_HOST"] = host
                srv._serve_request(env, lambda s, h: statuses.append(s))
                assert statuses[0].startswith("200"), host

            # Wildcard bind host does not allow arbitrary external hostnames.
            srv._bind_host = "0.0.0.0"
            statuses.clear()
            env["HTTP_HOST"] = "evil.example"
            srv._serve_request(env, lambda s, h: statuses.append(s))
            assert statuses[0].startswith("403")
        finally:
            srv.server_close()

    def test_serve_reloads_config_per_rebuild_not_cached_mutable_object(self, tmp_path, monkeypatch):
        cfg_p = _cfg_file(tmp_path)
        captured = []

        class FakeServer:
            def __init__(self, builder, **kw):
                self.builder = builder
                self.url = ""
                self.error_handler = None

            def watch(self, *a, **k):
                pass

            def serve(self, **kw):
                # Trigger a rebuild through the registered builder.
                self.builder()
                raise KeyboardInterrupt()

            def shutdown(self, **kw):
                pass

            def serve_forever(self):
                pass

        from docsforge import serve as serve_mod
        monkeypatch.setattr(serve_mod, "LiveReloadServer", FakeServer)
        monkeypatch.setattr(serve_mod, "_find_available_port", lambda h, p, max_attempts=200: p)
        monkeypatch.setattr(serve_mod, "build", lambda cfg, **kw: captured.append(cfg))
        with contextlib.suppress(SystemExit):
            serve_mod.serve(config_file=str(cfg_p), livereload=False, open_in_browser=False)
        assert len(captured) >= 2
        assert captured[0] is not captured[1]

"""Unit tests for docsforge.build."""
from __future__ import annotations

import json
import struct
import textwrap
import threading
import zlib
from pathlib import Path
from typing import ClassVar
from unittest.mock import Mock, patch

import jinja2
import pytest

from docsforge import build as build_mod
from docsforge.build import (
    _build_page,
    _default_page_lock,
    _finalize_build,
    _populate_changed_pages,
    _remove_orphaned_output,
    _restore_missing_static_outputs,
    _write_outputs,
)
from docsforge.config_base import load_config
from docsforge.exceptions import BuildError
from docsforge.files import File, Files
from docsforge.pages import Page


def _load_config(tmp_path: Path):
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "index.md").write_text("# Home\n")
    cfg = tmp_path / "docsforge.yml"
    cfg.write_text(
        textwrap.dedent(
            """
            site_name: Test
            docs_dir: docs
            site_dir: site
            privacy: false
            theme:
              name: material
              palette:
                - scheme: default
                  primary: teal
                  accent: teal
            """
        ).strip()
        + "\n"
    )
    return load_config(config_file=str(cfg))


class TestWriteOutputsStrictMode:
    def test_re_raises_in_strict_mode(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        cfg.strict = True
        monkeypatch.chdir(tmp_path)

        file = File("page.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        files = Files([file])
        Page(None, file, cfg)

        planner = Mock()
        planner.should_rebuild.return_value = True

        nav = Mock()
        env = Mock()
        env.get_template.return_value = Mock(render=Mock(return_value="<p>x</p>"))

        cfg.plugins.on_env = Mock(return_value=env)
        cfg.plugins.on_post_build = Mock()

        def _bad_build_page(*args, **kwargs):
            raise BuildError("page failure")

        monkeypatch.setattr(build_mod, "_build_page", _bad_build_page)

        with pytest.raises(BuildError, match="page failure"):
            _write_outputs(cfg, files, nav, env, planner, [file], lambda level: True)

    def test_swallows_errors_when_not_strict(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        cfg.strict = False
        monkeypatch.chdir(tmp_path)

        file = File("page.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        files = Files([file])
        Page(None, file, cfg)

        planner = Mock()
        planner.should_rebuild.return_value = True

        nav = Mock()
        env = Mock()
        env.get_template.return_value = Mock(render=Mock(return_value="<p>x</p>"))

        cfg.plugins.on_env = Mock(return_value=env)
        cfg.plugins.on_post_build = Mock()

        def _bad_build_page(*args, **kwargs):
            raise BuildError("page failure")

        monkeypatch.setattr(build_mod, "_build_page", _bad_build_page)

        # Should not raise when strict is False.
        _write_outputs(cfg, files, nav, env, planner, [file], lambda level: True)


class TestPopulateChangedPagesErrors:
    """Populate must follow the same strict/non-strict policy as _write_outputs.

    Previously any populate error aborted the build even when `strict` was
    False, so one bad page killed an otherwise-fine incremental build.
    """

    def _setup(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)

        file_a = File("a.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        file_b = File("b.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        files = Files([file_a, file_b])
        Page(None, file_a, cfg)
        Page(None, file_b, cfg)

        def _bad_populate(*args, **kwargs):
            raise BuildError("boom")

        monkeypatch.setattr(build_mod, "_populate_page", _bad_populate)
        return cfg, files, [file_a, file_b]

    def test_non_strict_logs_and_marks_failed(self, tmp_path, monkeypatch, caplog):
        cfg, files, doc_files = self._setup(tmp_path, monkeypatch)
        cfg.strict = False

        with caplog.at_level("WARNING", logger="docsforge.build"):
            plans = _populate_changed_pages(cfg, files, Mock(), doc_files, lambda level: True, None)

        assert "failed to render" in caplog.text
        # Every page is marked failed so the write stage skips all of them.
        assert [plan.populate_failed for plan in plans] == [True, True]

    def test_strict_raises(self, tmp_path, monkeypatch):
        cfg, files, doc_files = self._setup(tmp_path, monkeypatch)
        cfg.strict = True

        with pytest.raises(BuildError, match="boom"):
            _populate_changed_pages(cfg, files, Mock(), doc_files, lambda level: True, None)

    def test_failed_pages_are_not_written(self, tmp_path, monkeypatch):
        """A page that failed to populate must not be rendered in _write_outputs."""
        cfg, files, doc_files = self._setup(tmp_path, monkeypatch)
        cfg.strict = False

        planner = Mock()
        planner.should_rebuild.return_value = True
        plans = _populate_changed_pages(cfg, files, planner, doc_files, lambda level: True, None)

        written = []
        monkeypatch.setattr(build_mod, "_build_page", lambda page, *a, **k: written.append(page))

        nav = Mock()
        env = Mock()
        env.get_template.return_value = Mock(render=Mock(return_value="<p>x</p>"))
        cfg.plugins.on_env = Mock(return_value=env)
        cfg.theme.static_templates = []
        cfg.extra_templates = []
        planner.validation = {}

        built_any, built_sources = _write_outputs(
            cfg, files, nav, env, planner, doc_files, lambda level: True, plans=plans
        )

        assert written == []
        assert built_any is False
        assert built_sources == set()


class TestFinalizeBuildOrder:
    def test_pwa_generation_runs_after_post_build(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)

        calls = []
        cfg.plugins.on_post_build = Mock(side_effect=lambda **kw: calls.append("on_post_build"))

        planner = Mock()
        planner.save = Mock()

        warning_counter = Mock()
        warning_counter.get_counts.return_value = None

        with patch.object(build_mod, "_generate_pwa_manifest_and_precache", lambda *a, **k: calls.append("pwa")):
            _finalize_build(
                cfg,
                Files([]),
                Mock(homepage=None),
                planner,
                warning_counter,
                built_any=True,
                sources_changed=False,
                nav_changed=False,
                config_path=Path("docsforge.yml"),
                theme_sig="",
                built_sources=set(),
                start=0.0,
            )

        assert calls == ["on_post_build", "pwa"]


class TestFinalizeBuildOptimizesAssets:
    """Asset optimization must run even on incremental builds with no changes."""

    def test_optimize_assets_runs_when_nothing_changed(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)

        planner = Mock()
        planner.save = Mock()

        warning_counter = Mock()
        warning_counter.get_counts.return_value = None

        optimize_calls = []

        def fake_optimize(site_dir, **kwargs):
            optimize_calls.append((site_dir, kwargs))

        # Avoid running real plugin post_build handlers and PWA generation;
        # they require a full build state this test does not set up.
        cfg.plugins.on_post_build = Mock()

        with (
            patch.object(build_mod, "optimize_assets", fake_optimize),
            patch.object(build_mod, "_generate_pwa_manifest_and_precache", Mock()),
        ):
            _finalize_build(
                cfg,
                Files([]),
                Mock(homepage=None),
                planner,
                warning_counter,
                built_any=False,
                sources_changed=False,
                nav_changed=False,
                config_path=Path("docsforge.yml"),
                theme_sig="",
                built_sources=set(),
                start=0.0,
            )

        assert optimize_calls == [
            (
                cfg.site_dir,
                {
                    "built_any": False,
                    "sources_changed": False,
                    "cache_dir": planner.cache.cache_dir,
                    "site_url": cfg.site_url or "",
                    "protected_paths": set(),
                },
            )
        ]


class TestInstantNavigationBundleIgnoresI18nAlternates:
    """i18n hreflang alternates must never reach the bundle's alternate
    integration: for every locale they share the same locale-agnostic URL, and
    duplicate <link rel=alternate> entries would make it fetch a per-page
    sitemap.xml (404s). The suppression is template-side — base.html only
    emits config.extra.alternate links — so the upstream selector is safe."""

    def test_template_does_not_emit_i18n_alternates(self):
        from docsforge import utils

        theme_dir = utils.get_theme_dir("material")
        base = Path(theme_dir) / "base.html"
        content = base.read_text(encoding="utf-8", errors="ignore")
        # Only explicitly configured versioned alternates are emitted.
        assert "config.extra.alternate is iterable" in content
        # The i18n alternate suppression is documented in the template.
        assert "i18n alternates are deliberately NOT emitted" in content

    def test_bundle_uses_upstream_alternate_selector(self):
        from docsforge import utils

        theme_dir = utils.get_theme_dir("material")
        bundle_path = Path(theme_dir) / "assets" / "javascripts" / "bundle.min.js"
        if not bundle_path.exists():
            pytest.skip("Vendored bundle not present")

        content = bundle_path.read_text(encoding="utf-8", errors="ignore")
        # Upstream v9.7.7 selector (all link[rel=alternate]). Safe because
        # base.html never emits i18n alternates (see test above).
        assert "link[rel=alternate]" in content


class TestBuildPageLock:
    def test_default_lock_is_shared_module_singleton(self):
        # The fallback lock used when _page_lock is None must be shared across
        # calls, otherwise concurrent calls serialize on different locks. It
        # must also be re-entrant: plugin hooks invoked while the lock is held
        # can re-enter _build_page-adjacent code on the same thread.
        assert isinstance(_default_page_lock, type(threading.RLock()))
        # _build_page signature keeps _page_lock default as None for callers.
        assert _build_page.__defaults__[-1] is None


class TestWriteOutputsSuccessTracking:
    def test_returns_false_when_all_pages_fail(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        cfg.strict = False
        monkeypatch.chdir(tmp_path)

        file = File("page.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        files = Files([file])
        Page(None, file, cfg)

        planner = Mock()
        planner.should_rebuild.return_value = True

        nav = Mock()
        env = Mock()
        env.get_template.return_value = Mock(render=Mock(return_value="<p>x</p>"))

        cfg.plugins.on_env = Mock(return_value=env)
        cfg.plugins.on_post_build = Mock()

        def _bad_build_page(*args, **kwargs):
            raise BuildError("page failure")

        monkeypatch.setattr(build_mod, "_build_page", _bad_build_page)

        result = _write_outputs(cfg, files, nav, env, planner, [file], lambda level: True)
        assert result == (False, set())


class TestRemoveOrphanedOutput:
    def test_logs_warning_on_oserror(self, tmp_path, caplog):
        missing = tmp_path / "does_not_exist.html"
        with caplog.at_level("WARNING", logger="docsforge.build"):
            _remove_orphaned_output(missing)
        assert "Could not remove orphaned output" in caplog.text


class TestBuildExtraTemplateUsesEnv:
    """Extra templates must be compiled against the theme Jinja environment."""

    def test_renders_with_theme_env_globals(self, tmp_path, monkeypatch):
        from docsforge.build import _build_extra_template

        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)

        env = jinja2.Environment()
        env.globals["custom_global"] = "rendered-from-env"

        extra_file = File(
            "extra.html",
            src_dir=None,
            dest_dir=cfg.site_dir,
            use_directory_urls=cfg.use_directory_urls,
        )
        extra_file.content_string = "<span>{{ custom_global }}</span>"
        files = Files([extra_file])

        cfg.plugins = Mock()
        cfg.plugins.on_pre_template = lambda template, **kw: template
        cfg.plugins.on_template_context = lambda context, **kw: context
        cfg.plugins.on_post_template = lambda output, **kw: output

        _build_extra_template("extra.html", env, files, cfg, Mock())

        dest_path = Path(extra_file.abs_dest_path)
        assert dest_path.is_file()
        rendered = dest_path.read_text()
        assert "<span>rendered-from-env</span>" in rendered


class TestPwaManifestIcons:
    """Manifest icon metadata must be read from the actual image files."""

    @staticmethod
    def _make_png(width: int, height: int) -> bytes:
        signature = b"\x89PNG\r\n\x1a\n"

        def chunk(chunk_type: bytes, data: bytes) -> bytes:
            chunk_data = struct.pack(">I", len(data)) + chunk_type + data
            crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
            return chunk_data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
        # One filter byte plus one RGBA pixel per row.
        raw = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
        idat = zlib.compress(raw)
        return signature + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")

    def test_detects_size_and_mime_for_favicon_and_logo(self, tmp_path, monkeypatch):
        from docsforge.build import _generate_pwa_manifest_and_precache

        docs = tmp_path / "docs"
        docs.mkdir()
        site = tmp_path / "site"
        site.mkdir()

        (docs / "favicon.png").write_bytes(self._make_png(48, 48))
        (docs / "logo.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 64"><rect/></svg>'
        )

        class FakeTheme:
            static_templates: ClassVar[list] = []

            def get(self, key: str, default=None):
                return {"favicon": "favicon.png", "logo": "logo.svg"}.get(key, default)

        class OfflineMode:
            mode = "cache-first"

        class FakeConfig:
            site_dir = str(site)
            docs_dir = str(docs)
            site_name = "Test Site"
            site_description = "Test description"
            site_url = None
            config_file_path = ""
            extra: ClassVar[dict] = {}
            theme = FakeTheme()
            offline = OfflineMode()

        with patch.object(build_mod, "_generate_cache_manifest"):
            _generate_pwa_manifest_and_precache(FakeConfig(), Files([]), Mock(homepage=None), None)

        manifest = json.loads((site / "manifest.json").read_text())
        icons = {icon["src"]: icon for icon in manifest["icons"]}

        assert icons["favicon.png"]["sizes"] == "48x48"
        assert icons["favicon.png"]["type"] == "image/png"
        assert icons["logo.svg"]["sizes"] == "128x64"
        assert icons["logo.svg"]["type"] == "image/svg+xml"


class TestPrepareBuildMdxConfigs:
    """Mermaid fence injection must not mutate the original mdx_configs dict."""

    def test_works_on_deep_copy_of_mdx_configs(self, tmp_path, monkeypatch):
        from docsforge.build import _prepare_build

        cfg = _load_config(tmp_path)
        original = {
            "pymdownx.superfences": {
                "custom_fences": [{"name": "existing"}],
            },
        }
        cfg["mdx_configs"] = original

        planner = Mock()
        planner.should_full_rebuild.return_value = False
        planner.invalidate = Mock()

        cfg.plugins = Mock()
        cfg.plugins.on_config.return_value = cfg
        cfg.plugins.on_pre_build = Mock()

        config_path = tmp_path / "docsforge.yml"
        config, _, _ = _prepare_build(cfg, planner, config_path, "theme_sig", None)

        # Original object must be untouched.
        assert original == {
            "pymdownx.superfences": {
                "custom_fences": [{"name": "existing"}],
            },
        }
        # A new copy should have been installed on the config.
        assert config["mdx_configs"] is not original
        fences = config["mdx_configs"]["pymdownx.superfences"]["custom_fences"]
        assert any(fence.get("name") == "mermaid" for fence in fences)


class TestRestoreMissingStaticOutputs:
    """Post-optimizer safety net: missing site outputs with a live source
    come back; intentional deletions and pages are never touched."""

    def test_restores_missing_static_file(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)
        src = tmp_path / "docs" / "extra.css"
        src.write_text("body {}\n")
        dest = Path(cfg.site_dir) / "extra.css"
        assert not dest.exists()
        files = Files([File("extra.css", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)])
        assert _restore_missing_static_outputs(files) == 1
        assert dest.exists()

    def test_skips_present_and_missing_source(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)
        src = tmp_path / "docs" / "keep.css"
        src.write_text("a {}\n")
        files = Files([File("keep.css", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)])
        assert _restore_missing_static_outputs(files) == 1
        # Present now: no-op.
        assert _restore_missing_static_outputs(files) == 0
        # Source gone: skipped, not an error.
        ghost = File("ghost.css", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        assert _restore_missing_static_outputs(Files([ghost])) == 0

    def test_skips_docs_pages_and_optimizer_dirs(self, tmp_path, monkeypatch):
        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)
        # Sources exist, so only the managed-dir / page skips can explain
        # a zero restore count.
        (tmp_path / "docs" / ".icons").mkdir(parents=True)
        (tmp_path / "docs" / ".icons" / "a.svg").write_text("<svg></svg>")
        (tmp_path / "docs" / "assets" / "images" / "social").mkdir(parents=True)
        (tmp_path / "docs" / "assets" / "images" / "social" / "card.png").write_bytes(b"png")
        page = File("index.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        icon = File(".icons/a.svg", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        image = File(
            "assets/images/social/card.png",
            cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls,
        )
        files = Files([page, icon, image])
        assert _restore_missing_static_outputs(files) == 0
        assert not (Path(cfg.site_dir) / ".icons" / "a.svg").exists()
        assert not (Path(cfg.site_dir) / "assets" / "images" / "social" / "card.png").exists()


class TestParallelBuildActiveIsolation:
    """Regression: concurrent page renders must not bake each other's nav
    highlights into the output (merged nav items, overlapping sticky
    section headers). A barrier inside the template render forces the
    overlap deterministically: without per-thread active isolation both
    renders observe both pages active."""

    def test_concurrent_renders_observe_singular_active(self, tmp_path, monkeypatch):
        from docsforge.files import Files
        from docsforge.nav import Section

        cfg = _load_config(tmp_path)
        monkeypatch.chdir(tmp_path)
        # Plugins initialize shared state in on_config (as _prepare_build
        # runs it); without this, hooks fail for reasons unrelated to the
        # active-flag isolation under test.
        cfg = cfg.plugins.on_config(cfg)
        # The blog plugin needs its on_files phase (entrypoint resolution)
        # before its page hooks run; that phase is out of scope here, so the
        # plugin is disabled — the test targets _build_page's active-flag
        # isolation, not blog rendering. Blog is opt-in now, so it is usually
        # absent already; disable it only when a config still loads it.
        blog = cfg.plugins.get("material/blog")
        if blog is not None:
            blog.config.enabled = False
        for name in ("a.md", "b.md"):
            (tmp_path / "docs" / name).write_text(f"# {name}\n")

        files = []
        pages = []
        for name in ("a.md", "b.md"):
            file = File(name, cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
            files.append(file)
            page = Page(None, file, cfg)
            page.markdown = f"# {name}\n"
            page.content = f"<h1>{name}</h1>"
            page.meta = {}
            page.toc = []
            pages.append(page)
        pa, pb = pages
        sec = Section("S", pages)
        pa.parent = sec
        pb.parent = sec
        doc_files = Files(files)

        barrier = threading.Barrier(2)
        seen: dict[str, tuple[bool, bool, bool]] = {}

        def fake_render(context):
            barrier.wait(timeout=30)
            page = context["page"]
            seen[page.file.src_uri] = (pa.active, pb.active, sec.active)
            return "<p>ok</p>"

        template = Mock()
        template.render = Mock(side_effect=fake_render)
        env = Mock()
        env.get_template = Mock(return_value=template)

        lock = threading.RLock()
        threads = [
            threading.Thread(
                target=_build_page,
                args=(page, cfg, doc_files, Mock(), env, True, False, lock),
            )
            for page in pages
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
            assert not t.is_alive()

        assert seen == {
            "a.md": (True, False, True),
            "b.md": (False, True, True),
        }


class TestInterruptibleWaits:
    """_wait_future/_as_completed match result()/as_completed() semantics."""

    def test_wait_future_returns_value(self):
        import concurrent.futures

        from docsforge.build import _wait_future

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            assert _wait_future(ex.submit(lambda: 42)) == 42

    def test_wait_future_reraises(self):
        import concurrent.futures

        from docsforge.build import _wait_future

        def boom():
            raise ValueError("x")

        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        with ex, pytest.raises(ValueError, match="x"):
            _wait_future(ex.submit(boom))

    def test_as_completed_yields_all(self):
        import concurrent.futures
        import time

        from docsforge.build import _as_completed

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            slow = ex.submit(lambda: (time.sleep(0.3), "slow")[1])
            fast = ex.submit(lambda: "fast")
            order = [f.result() for f in _as_completed([slow, fast])]
        assert order == ["fast", "slow"]

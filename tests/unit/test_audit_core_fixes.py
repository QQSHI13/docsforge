"""Regression tests for audit fixes in core build/config/CLI modules."""

from __future__ import annotations

import concurrent.futures
import json
import textwrap
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from click.testing import CliRunner

import docsforge.build as build_mod
from docsforge import cli_core, exceptions
from docsforge.__main__ import docsforge as cli_group
from docsforge.build import _build_page, _finalize_build, _generate_cache_manifest, _write_pages
from docsforge.config_base import BaseConfigOption, Config, ValidationError, load_config
from docsforge.config_options import DictOfItems, ListOfItems, Plugins, Theme, Type
from docsforge.files import File, Files
from docsforge.pages import Page
from docsforge.yaml_utils import RelativeDirPlaceholder


def _make_site(tmp_path: Path, extra_yml: str = "") -> Path:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "index.md").write_text("# Home\n")
    cfg_file = tmp_path / "docsforge.yml"
    cfg_file.write_text(
        "site_name: Test\ndocs_dir: docs\nsite_dir: site\nprivacy: false\n"
        + textwrap.dedent(extra_yml)
    )
    return cfg_file


class TestStrictDefaultAndPreflight:
    def test_cli_strict_defaults_to_none_and_yaml_strict_applies(self, tmp_path, monkeypatch):
        _make_site(tmp_path, "strict: true\n")
        monkeypatch.chdir(tmp_path)
        seen = {}

        def fake_build(cfg, **kwargs):
            seen["strict"] = cfg.strict

        monkeypatch.setattr("docsforge.build.build", fake_build)
        runner = CliRunner()
        result = runner.invoke(cli_group, ["build"])
        assert result.exit_code == 0, result.output
        assert seen["strict"] is True

    def test_cli_build_and_serve_skip_preflight_validator(self, tmp_path, monkeypatch):
        # INHERIT + shorthand nav used to fail Validator.check() preflight.
        (tmp_path / "base.yml").write_text("site_name: Inherited\n")
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "index.md").write_text("# Home\n")
        (tmp_path / "docsforge.yml").write_text(
            "INHERIT: base.yml\ndocs_dir: docs\nsite_dir: site\nprivacy: false\n"
            "nav:\n  - {Home: /}\n"
        )
        cfg = load_config(config_file=str(tmp_path / "docsforge.yml"))
        assert cfg.site_name == "Inherited"

        monkeypatch.chdir(tmp_path)
        # Non-fatal preflight may run and report, but must never abort.
        monkeypatch.setattr("docsforge.cli_core.Validator.check", lambda **kw: 1)
        monkeypatch.setattr("docsforge.build.build", lambda cfg, **kw: None)
        result = CliRunner().invoke(cli_group, ["build"])
        assert result.exit_code == 0, result.output

        # `docsforge check` itself must remain strict and return non-zero.
        check_result = CliRunner().invoke(cli_group, ["check"])
        assert check_result.exit_code != 0

    def test_cli_bad_config_exits_nonzero_without_raw_traceback(self, tmp_path, monkeypatch):
        _make_site(tmp_path, "theme:\n  custom_dir: [123]\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("docsforge.cli_core._check_optional_deps", lambda: None)
        result = CliRunner().invoke(cli_group, ["build"])
        assert result.exit_code != 0
        assert "Traceback" not in result.output

    def test_build_engine_strict_none_omits_kwarg(self, monkeypatch, tmp_path):
        seen = {}

        def fake_load_config(**kwargs):
            seen.update(kwargs)
            return Mock(plugins=Mock(on_startup=lambda **k: None, on_shutdown=lambda **k: None))

        monkeypatch.setattr("docsforge.config_base.load_config", fake_load_config)
        monkeypatch.setattr("docsforge.build.build", lambda cfg, **kw: None)
        assert cli_core.BuildEngine.build(config_file=str(tmp_path / "docsforge.yml"), strict=None) == 0
        assert "strict" in seen and seen["strict"] is None


class TestConfigValidationFixes:
    def test_theme_custom_dir_must_be_string(self, tmp_path):
        opt = Theme()
        opt.pre_validation(Mock(config_file_path=str(tmp_path / "docsforge.yml")), "theme")
        with pytest.raises(ValidationError, match="'custom_dir' must be a string"):
            opt.run_validation({"name": "material", "custom_dir": ["not", "str"]})

    def test_list_and_dict_of_items_accept_null_with_defaults(self):
        lst = ListOfItems(Type(str), default=["a"])
        assert lst.validate(None) == ["a"]
        dct = DictOfItems(Type(str), default={"x": "y"})
        assert dct.validate(None) == {"x": "y"}

        # Default must not be mutated across runs.
        lst.validate(None).append("mutated")
        assert lst.validate(None) == ["a"]

    def test_extra_javascript_null_loads(self, tmp_path):
        _make_site(tmp_path, "extra_javascript: null\nwatch: null\nhooks: null\n")
        cfg = load_config(config_file=str(tmp_path / "docsforge.yml"))
        assert cfg.extra_javascript == []

    def test_option_warnings_reset_on_exception(self):
        class BadOpt(BaseConfigOption):
            def run_validation(self, value):
                self.warnings.append("stale warning")
                raise RuntimeError("boom")

        class MyCfg(Config):
            foo = BadOpt()

        # Use legacy-style schema registration on an instance.
        cfg = Config(())
        bad = BadOpt()
        cfg._schema = (("foo", bad),)
        cfg._schema_keys = {"foo"}
        cfg.data = {"foo": 1}
        with pytest.raises(RuntimeError):
            cfg._validate()
        assert bad.warnings == []

    def test_plugins_not_shared_across_load_config_calls(self, tmp_path):
        cfg_path = _make_site(tmp_path)
        c1 = load_config(config_file=str(cfg_path))
        c2 = load_config(config_file=str(cfg_path))
        for name in c1.plugins:
            assert c1.plugins[name] is not c2.plugins.get(name), name

    def test_plugin_namespace_guard_handles_non_dict_non_str_theme(self):
        p = Plugins()
        p._config = {"theme": 42}
        p.installed_plugins = {"search": Mock()}
        with patch.object(p, "load_plugin", return_value=Mock()) as lp:
            p.load_plugin_with_namespace("search", {})
            assert lp.call_args[0][0] == "search"

    def test_typeerror_in_validation_surfaces_as_configuration_error(self, tmp_path, monkeypatch):
        _make_site(tmp_path)
        monkeypatch.setattr(Config, "validate", lambda self: (_ for _ in ()).throw(TypeError("bad type")))
        with pytest.raises(exceptions.ConfigurationError, match="bad type"):
            load_config(config_file=str(tmp_path / "docsforge.yml"))


class TestFailedPageCachingAndStrictSave:
    def test_build_page_non_strict_reraises_and_write_pages_does_not_cache(
        self, tmp_path, monkeypatch
    ):
        cfg_file = _make_site(tmp_path)
        monkeypatch.chdir(tmp_path)
        cfg = load_config(config_file=str(cfg_file))
        cfg.strict = False
        f = File("index.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        Page(None, f, cfg)
        f.page.markdown = "# x"
        f.page.content = "<p>x</p>"
        cfg.plugins.on_config(cfg)
        env = Mock()
        env.get_template.return_value = Mock(render=Mock(side_effect=RuntimeError("render fail")))

        with pytest.raises(RuntimeError, match="render fail"):
            _build_page(f.page, cfg, [f], Mock(), env)

        # Now _write_pages must swallow via _page_failure and NOT update cache.
        planner = Mock()
        plan = build_mod._PagePlan(
            page=f.page,
            source_path=Path(f.abs_src_path),
            output_path=Path(f.abs_dest_path),
            deps=[],
            rebuild=True,
        )
        built_any, built_sources = _write_pages(
            cfg, Files([f]), Mock(), env, planner, [f], plans=[plan]
        )
        assert built_any is False
        assert built_sources == set()
        planner.update_cache.assert_not_called()

    def test_strict_abort_before_planner_save(self, tmp_path):
        cfg_file = _make_site(tmp_path)
        cfg = load_config(config_file=str(cfg_file))
        planner = Mock()
        planner.cache.cache_dir = None
        warning_counter = Mock()
        warning_counter.get_counts.return_value = [("Warning", 1)]
        cfg.plugins.on_config(cfg)
        cfg.plugins.on_post_build = Mock()

        with (
            patch.object(build_mod, "write_rules"),
            patch.object(build_mod, "_restore_missing_static_outputs"),
            patch.object(build_mod, "optimize_assets"),
            patch.object(build_mod, "_generate_pwa_manifest_and_precache"),pytest.raises(exceptions.Abort)
        ):
            _finalize_build(
                cfg,
                Files([]),
                Mock(homepage=None),
                planner,
                warning_counter,
                built_any=True,
                built_sources=set(),
                sources_changed=True,
                nav_changed=False,
                config_path=cfg_file,
                theme_sig="",
                start=0.0,
            )
        planner.save.assert_not_called()


class TestParallelCurrentPageAndSnippets:
    def test_relative_placeholder_uses_thread_local_override(self, tmp_path):
        cfg = load_config(config_file=str(_make_site(tmp_path)))
        cfg.docs_dir = str(tmp_path / "docs")
        placeholder = RelativeDirPlaceholder(cfg)
        results = []
        barrier = threading.Barrier(2)

        def worker(name):
            f = File(f"{name}/doc.md", cfg.docs_dir, cfg.site_dir, True)
            pg = Page(None, f, cfg)
            cfg._current_page = pg  # shared global deliberately set to same/other page
            set_render = build_mod.set_render_current_page
            set_render(pg)
            try:
                barrier.wait()
                results.append((name, Path(placeholder.value()).name))
            finally:
                set_render(None)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(worker, ["alpha", "beta"]))
        assert sorted(results) == [("alpha", "alpha"), ("beta", "beta")]
        assert getattr(threading.current_thread(), "name", "")  # sanity

    def test_populate_page_sets_current_page_for_hooks_and_thread_local_render(
        self, tmp_path, monkeypatch
    ):
        cfg_file = _make_site(tmp_path)
        monkeypatch.chdir(tmp_path)
        cfg = load_config(config_file=str(cfg_file))
        f = File("index.md", cfg.docs_dir, cfg.site_dir, cfg.use_directory_urls)
        pg = Page(None, f, cfg)
        f.page = pg
        seen = {}

        orig_render = pg.render

        def fake_render(c, files):
            ph = RelativeDirPlaceholder(c)
            seen["render_dir"] = ph.value()
            seen["global_during_render"] = c._current_page
            return orig_render(c, files)

        pg.render = fake_render
        def _md(md, page, config, files):
            seen["md_page"] = page
            return md

        def _html(html, page, config, files):
            seen["content_page"] = page
            return html

        monkeypatch.setattr(cfg.plugins, "on_page_markdown", _md)
        monkeypatch.setattr(cfg.plugins, "on_page_content", _html)
        build_mod._populate_page(pg, cfg, Files([f]), plugin_lock=threading.RLock())
        assert seen["render_dir"] == cfg.docs_dir
        assert seen["md_page"] is pg
        assert seen["content_page"] is pg

    def test_page_deps_includes_snippet_base_path(self, tmp_path, monkeypatch):
        (tmp_path / "snippets").mkdir()
        snip = tmp_path / "snippets" / "part.txt"
        snip.write_text("snippet content\n")
        cfg_file = _make_site(
            tmp_path,
            textwrap.dedent(
                """\
                markdown_extensions:
                  - pymdownx.snippets
                """
            ),
        )
        monkeypatch.chdir(tmp_path)
        cfg = load_config(config_file=str(cfg_file))
        f = File("index.md", cfg.docs_dir, cfg.site_dir, True)
        pg = Page(None, f, cfg)
        pg.markdown = '--8<-- "part.txt"\n'
        cfg["mdx_configs"] = {"pymdownx.snippets": {"base_path": ["snippets"]}}
        deps = build_mod._page_deps(pg, cfg, Files([f]))
        assert str(snip.resolve()) in deps


class TestCacheManifestBuiltHash:
    def test_manifest_hashes_built_file_not_markdown_source(self, tmp_path):
        site = tmp_path / "site"
        (site / "sub").mkdir(parents=True)
        built = site / "sub" / "index.html"
        built.write_text("<html>v1</html>")
        md_src = tmp_path / "sub.md"
        md_src.write_text("# unchanged source")

        f = Mock()
        f.inclusion.is_included.return_value = True
        f.inclusion.is_not_in_nav.return_value = False
        f.abs_src_path = str(md_src)
        f.url = "sub/"
        files = Files([f])
        files.documentation_pages = Mock(return_value=[f])  # type: ignore[method-assign]

        _generate_cache_manifest(str(site), ["sub/"], files)
        m1 = json.loads((site / "cache-manifest.json").read_text())
        built.write_text("<html>v2 — changed template output, same md</html>")
        _generate_cache_manifest(str(site), ["sub/"], files)
        m2 = json.loads((site / "cache-manifest.json").read_text())
        assert m1["files"]["sub/"] != m2["files"]["sub/"]
        assert m1["version"] != m2["version"]
        assert m1["sizes"]["sub/"] != m2["sizes"]["sub/"]

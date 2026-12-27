"""Regression tests for the TikZ, PDF, fetch and privacy security audit fixes."""
from __future__ import annotations

import asyncio
import http.server
import logging
import shutil
import socket
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
import requests

from docsforge import fetch as fetch_mod
from docsforge import pdf as pdf_mod
from docsforge import tikz as tikz_mod
from docsforge.core import privacy as privacy_mod
from docsforge.core.privacy import PrivacyPlugin

# ---------------------------------------------------------------------------
# TikZ: opt-in + openin_any=p
# ---------------------------------------------------------------------------


def _tikz_config(tmp_path: Path, tikz_value):
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "diag.tex").write_text("\\begin{tikzpicture}\\draw (0,0)--(1,1);\\end{tikzpicture}")
    return SimpleNamespace(
        docs_dir=str(docs),
        site_dir=str(tmp_path / "site"),
        tikz=tikz_value,
        tikz_preamble=[],
        concurrency=1,
    )


class TestTikzOptInAndFlags:
    @pytest.mark.parametrize("value", [None, False])
    def test_unset_or_false_tikz_does_not_compile(self, tmp_path: Path, monkeypatch, value):
        called = []
        monkeypatch.setattr(tikz_mod, "_has_tool", lambda name: True)
        monkeypatch.setattr(
            tikz_mod, "_compile_tex_to_svg", lambda *a, **k: called.append(a) or True
        )
        assert tikz_mod.compile_tikz_files(_tikz_config(tmp_path, value)) == []
        assert called == []

    def test_tikz_true_compiles_and_passes_openin_any_p(self, tmp_path: Path, monkeypatch):
        cfg = _tikz_config(tmp_path, True)
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[0] in ("latex", "pdflatex"):
                ext = ".dvi" if cmd[0] == "latex" else ".pdf"
                (Path(kwargs["cwd"]) / Path(cmd[-1]).with_suffix(ext).name).write_text("x")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(tikz_mod, "_has_tool", lambda name: True)
        monkeypatch.setattr(tikz_mod, "_run_tool", fake_run)
        monkeypatch.setattr(
            tikz_mod, "_run_dvisvgm", lambda dvi, out, cwd, name: out.write_text("svg") or True
        )
        monkeypatch.setattr(
            tikz_mod,
            "CacheManager",
            lambda: SimpleNamespace(get_tikz_hashes=dict, set_tikz_hashes=lambda h: None),
        )

        result = tikz_mod.compile_tikz_files(cfg)
        assert len(result) == 1
        latex_cmds = [c for c in calls if c[0] in ("latex", "pdflatex")]
        assert latex_cmds
        for cmd in latex_cmds:
            assert "-no-shell-escape" in cmd
            assert "-cnf-line=openin_any=p" in cmd

    def test_pdflatex_fallback_passes_openin_any_p(self, tmp_path: Path, monkeypatch):
        tex = tmp_path / "d.tex"
        tex.write_text("\\begin{tikzpicture}\\end{tikzpicture}")
        out = tmp_path / "d.svg"
        cmds: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            cmds.append(cmd)
            if cmd[0] == "pdflatex":
                (Path(kwargs["cwd"]) / "d.pdf").write_text("pdf")
            elif cmd[0] == "pdf2svg":
                Path(cmd[2]).write_text("svg")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def tools(name):
            return name in ("pdflatex", "pdf2svg")  # no `latex` -> pdflatex path

        monkeypatch.setattr(tikz_mod, "_has_tool", tools)
        monkeypatch.setattr(tikz_mod, "_run_tool", fake_run)
        assert tikz_mod._compile_tex_to_svg(tex, out) is True
        pdflatex_cmd = next(c for c in cmds if c[0] == "pdflatex")
        assert "-cnf-line=openin_any=p" in pdflatex_cmd


class TestTikzSandboxDegradation:
    """Sandbox is best-effort: never fails on missing/broken bwrap, degrades with a warning."""

    def test_missing_bwrap_runs_with_clean_env_and_warns_once(self, monkeypatch, caplog):
        monkeypatch.setattr(tikz_mod, "_BWRAP_CACHE", None)
        monkeypatch.setattr(tikz_mod, "_bwrap_support", lambda: None)
        monkeypatch.setattr(tikz_mod, "_SANDBOX_WARNED", False)
        monkeypatch.setenv("GITHUB_TOKEN", "super-secret-token")
        seen: list[dict] = []

        def fake_spawn(cmd, *, cwd, env):
            seen.append(env or {})
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        monkeypatch.setattr(tikz_mod, "_spawn", fake_spawn)
        with caplog.at_level(logging.WARNING, logger="docsforge.tikz"):
            r1 = tikz_mod._run_tool(["pdflatex", "a.tex"], cwd=None, name="a.tex", sandbox_paths=[])
            r2 = tikz_mod._run_tool(["dvisvgm", "a.dvi"], cwd=None, name="a.dvi", sandbox_paths=[])
        assert r1 is not None and r1.returncode == 0
        assert r2 is not None and r2.returncode == 0
        assert all("GITHUB_TOKEN" not in env for env in seen)
        # Warns once, not on every subprocess
        warnings = [r for r in caplog.records if "bubblewrap" in r.message]
        assert len(warnings) == 1

    def test_failing_bwrap_falls_back_and_succeeds_with_warning(self, monkeypatch, caplog):
        monkeypatch.setattr(tikz_mod, "_bwrap_support", lambda: "/usr/bin/bwrap")
        monkeypatch.setattr(tikz_mod, "_SANDBOX_WARNED", False)
        calls: list[list[str]] = []

        def fake_spawn(cmd, *, cwd, env):
            calls.append(cmd)
            if cmd[0] == "/usr/bin/bwrap":
                return subprocess.CompletedProcess(cmd, 1, "", "bwrap: Can't mount proc on /newroot/proc")
            return subprocess.CompletedProcess(cmd, 0, "compiled", "")

        monkeypatch.setattr(tikz_mod, "_spawn", fake_spawn)
        with caplog.at_level(logging.WARNING, logger="docsforge.tikz"):
            res = tikz_mod._run_tool(
                ["pdflatex", "a.tex"], cwd=Path("/tmp"), name="a.tex", sandbox_paths=[Path("/tmp")]
            )
        assert res is not None and res.returncode == 0 and res.stdout == "compiled"
        assert len(calls) == 2 and calls[0][0] == "/usr/bin/bwrap" and calls[1][0] == "pdflatex"
        assert any("running unsandboxed" in r.message for r in caplog.records)

    def test_bwrap_spawn_oserror_falls_back_without_raising(self, monkeypatch, caplog):
        monkeypatch.setattr(tikz_mod, "_bwrap_support", lambda: "/usr/bin/bwrap")
        monkeypatch.setattr(tikz_mod, "_SANDBOX_WARNED", False)

        def fake_spawn(cmd, *, cwd, env):
            if cmd[0] == "/usr/bin/bwrap":
                raise OSError("exec format error")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        monkeypatch.setattr(tikz_mod, "_spawn", fake_spawn)
        with caplog.at_level(logging.WARNING, logger="docsforge.tikz"):
            res = tikz_mod._run_tool(
                ["latex", "a.tex"], cwd=Path("/tmp"), name="a.tex", sandbox_paths=[Path("/tmp")]
            )
        assert res is not None and res.returncode == 0
        assert any("bubblewrap" in r.message for r in caplog.records)

    def test_latex_error_inside_bwrap_never_retried_unsandboxed(self, monkeypatch):
        """Security: probing a file hidden by bwrap must NOT trigger an unsandboxed run."""
        monkeypatch.setattr(tikz_mod, "_bwrap_support", lambda: "/usr/bin/bwrap")
        calls: list[list[str]] = []

        def fake_spawn(cmd, *, cwd, env):
            calls.append(cmd)
            if cmd[0] == "/usr/bin/bwrap":
                return subprocess.CompletedProcess(cmd, 1, "! LaTeX Error: File `/etc/hostname' not found.", "")
            return subprocess.CompletedProcess(cmd, 0, "LEAKED", "")

        monkeypatch.setattr(tikz_mod, "_spawn", fake_spawn)
        res = tikz_mod._run_tool(
            ["pdflatex", "evil.tex"], cwd=Path("/tmp"), name="evil.tex", sandbox_paths=[Path("/tmp")]
        )
        assert res is not None and res.returncode == 1
        assert len(calls) == 1, "must NOT retry unsandboxed when LaTeX itself failed inside bwrap"


@pytest.mark.slow
@pytest.mark.skipif(
    not all(shutil.which(t) for t in ("latex", "pdflatex")), reason="TeX toolchain missing"
)
class TestRealTeXOpeninAny:
    def test_simple_tikz_compiles_and_etc_hostname_blocked(self, tmp_path: Path, caplog):
        tex = tmp_path / "ok.tex"
        tex.write_text(
            "\\documentclass[border=2pt]{standalone}\\usepackage{tikz}\n"
            "\\begin{document}\\begin{tikzpicture}\\draw (0,0)--(1,1);\\end{tikzpicture}"
            "\\end{document}\n"
        )
        out = tmp_path / "ok.svg"
        assert tikz_mod._compile_tex_to_svg(tex, out) is True
        assert out.exists() and out.stat().st_size > 0

        hostname = Path("/etc/hostname").read_text().strip()
        evil = tmp_path / "evil.tex"
        evil.write_text(
            "\\documentclass{article}\\usepackage{tikz}\\begin{document}"
            "\\begin{tikzpicture}\\node {\\input{/etc/hostname}};\\end{tikzpicture}"
            "\\end{document}\n"
        )
        evil_out = tmp_path / "evil.svg"
        ok = tikz_mod._compile_tex_to_svg(evil, evil_out)
        if tikz_mod._bwrap_support():
            # Bubblewrap is present: the file-read must never reach the SVG.
            if ok and evil_out.exists():
                assert hostname not in evil_out.read_text(errors="ignore")
        else:
            # No bubblewrap: must NEVER fail or skip — degrades with a warning
            # and still compiles (with scrubbed env + -no-shell-escape).
            tikz_mod._SANDBOX_WARNED = False
            with caplog.at_level(logging.WARNING, logger="docsforge.tikz"):
                ok = tikz_mod._compile_tex_to_svg(evil, tmp_path / "degrade.svg")
            assert ok is True
            assert any("bubblewrap" in r.message for r in caplog.records)
        # Raw LaTeX without bubblewrap leaks /etc/hostname on TeX Live 2026.
        raw = tmp_path / "raw"
        raw.mkdir()
        (raw / "e.tex").write_text(evil.read_text())
        r = subprocess.run(
            ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "e.tex"],
            cwd=raw, check=False, capture_output=True, text=True, timeout=60,
        )
        pdf = raw / "e.pdf"
        assert r.returncode == 0 and pdf.exists()
        if not shutil.which("pdftotext"):
            return
        txt = subprocess.run(
            ["pdftotext", str(pdf), "-"], check=False, capture_output=True, text=True
        ).stdout
        assert hostname in txt


# ---------------------------------------------------------------------------
# PDF: context-level routing, no file access flag, popups closed
# ---------------------------------------------------------------------------


class TestPdfHardening:
    def test_launch_args_and_context_route(self, tmp_path: Path, monkeypatch):
        site = tmp_path / "site"
        site.mkdir()
        (site / "index.html").write_text("<h1>hi</h1>")
        seen: dict = {}

        class FakeContext:
            def __init__(self):
                self.handlers = {}
                self.pages = []

            async def route(self, pattern, handler):
                seen["route"] = (pattern, handler)

            def on(self, event, handler):
                self.handlers[event] = handler

            async def new_page(self):
                p = SimpleNamespace(emulate_media=self._noop)
                self.pages.append(p)
                return p

            async def _noop(self, **kw):
                pass

            async def close(self):
                pass

        ctx = FakeContext()

        class FakeBrowser:
            async def new_context(self):
                return ctx

            async def new_page(self):
                raise AssertionError("tabs must be created from the routed context")

            async def close(self):
                pass

        class FakeChromium:
            async def launch(self, **opts):
                seen["launch_opts"] = opts
                return FakeBrowser()

        class FakePlaywright:
            chromium = FakeChromium()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        async def fake_goto(*a, **kw):
            return None

        async def fake_evaluate(*a, **kw):
            return None

        async def fake_wait(*a, **kw):
            return None

        async def fake_pdf(**kw):
            Path(kw["path"]).write_bytes(b"%PDF-1.4")

        class FakeTab:
            emulate_media = staticmethod(ctx._noop)
            goto = staticmethod(fake_goto)
            evaluate = staticmethod(fake_evaluate)
            wait_for_function = staticmethod(fake_wait)
            pdf = staticmethod(fake_pdf)

        async def new_fake_tab():
            p = FakeTab()
            ctx.pages.append(p)
            return p

        ctx.new_page = new_fake_tab
        monkeypatch.setattr(pdf_mod, "async_playwright", FakePlaywright)
        monkeypatch.setattr(pdf_mod, "_find_browser", lambda: None)

        asyncio.run(pdf_mod._render(site, tmp_path / "out", concurrency=1))
        assert "--allow-file-access-from-files" not in seen["launch_opts"]["args"]
        assert seen["route"][0] == "**/*"
        assert "page" in ctx.handlers


@pytest.mark.slow
def test_real_chromium_multi_page_and_popup_blocked(tmp_path: Path, monkeypatch):
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext (poppler-utils) missing")
    browser_exe = pdf_mod._find_browser() or str(
        Path.home() / ".cache/ms-playwright/chromium-1234/chrome-linux64/chrome"
    )
    if not Path(browser_exe).is_file() or not pdf_mod.HAS_PLAYWRIGHT:
        pytest.skip("Chromium not available")
    monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE", browser_exe)

    site = tmp_path / "site"
    site.mkdir()
    secret = Path("/etc/hostname").read_text().strip()
    (site / "index.html").write_text(
        "<html><body><h1>First Page</h1>"
        "<script>window.open('file:///etc/hostname', '_blank');</script></body></html>"
    )
    (site / "second.html").write_text("<html><body><h1>Second Page</h1></body></html>")
    out = tmp_path / "pdf"
    asyncio.run(pdf_mod._render(site, out, concurrency=2))

    assert (out / "index.pdf").is_file() and (out / "second.pdf").is_file()
    t1 = subprocess.check_output(["pdftotext", str(out / "index.pdf"), "-"], text=True)
    t2 = subprocess.check_output(["pdftotext", str(out / "second.pdf"), "-"], text=True)
    assert "First Page" in t1 and secret not in t1
    assert "Second Page" in t2


# ---------------------------------------------------------------------------
# fetch.py: CGNAT / non-global IPs and DNS pinning
# ---------------------------------------------------------------------------


class TestFetchGuards:
    @pytest.mark.parametrize("ip", ["100.64.0.1", "100.127.255.254", "0.0.0.0", "240.0.0.1"])
    def test_cgnat_and_non_global_ips_internal(self, ip):
        assert fetch_mod.is_internal_host(ip) is True

    @pytest.mark.parametrize("ip", ["93.184.216.34", "1.1.1.1"])
    def test_public_ips_not_internal(self, ip):
        assert fetch_mod.is_internal_host(ip) is False

    def test_mixed_public_and_cgnat_host_rejected(self, monkeypatch):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *a, **k: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.64.0.1", 0)),
            ],
        )
        assert fetch_mod.is_internal_host("rebind.example") is True

    def test_session_has_pinned_adapters_and_internal_url_refused(self):
        s = fetch_mod._SESSION
        assert isinstance(s.adapters["http://"], fetch_mod._PinnedHTTPAdapter)
        assert isinstance(s.adapters["https://"], fetch_mod._PinnedHTTPAdapter)
        with pytest.raises(fetch_mod.FetchError) as exc:
            fetch_mod.fetch_bytes("http://100.64.0.1/metadata")
        assert exc.value.kind == fetch_mod.INTERNAL

    def test_pinned_adapter_uses_pin_ip_and_preserves_host_header(self):
        adapter = fetch_mod._PinnedHTTPAdapter()
        try:
            req = requests.Request(
                "GET",
                "http://public-cdn.example:8080/x",
                headers={fetch_mod._PIN_HEADER: "93.184.216.34"},
            ).prepare()
            conn = adapter.get_connection_with_tls_context(req, True)
            assert conn.host == "93.184.216.34"
            assert fetch_mod._PIN_HEADER not in req.headers
            assert req.headers["Host"] == "public-cdn.example:8080"

            # HTTPS: TLS SNI and cert hostname assertion stay on the domain.
            req_tls = requests.Request(
                "GET",
                "https://public-cdn.example/x",
                headers={fetch_mod._PIN_HEADER: "93.184.216.34"},
            ).prepare()
            conn_tls = adapter.get_connection_with_tls_context(req_tls, True)
            assert conn_tls.host == "93.184.216.34"
            assert conn_tls.conn_kw["server_hostname"] == "public-cdn.example"
            assert conn_tls.assert_hostname == "public-cdn.example"
            assert req_tls.headers["Host"] == "public-cdn.example"
        finally:
            adapter.close()

    def test_fetch_bytes_pins_validated_ip_without_second_dns_lookup(self, monkeypatch):
        """Rebinding attack: DNS answers public once (validation), then 127.0.0.1.

        The socket layer must receive the *validated* public IP from the first
        lookup, never a re-resolved address or hostname.
        """
        import urllib3.util.connection as u_conn

        connected_to = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"safe"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        real_getaddrinfo = socket.getaddrinfo

        def rebinding_dns(host, *args, **kwargs):
            if host == "rebinding.example":
                # Always claim a public IP for validation; only socket-level
                # re-resolution would try 127.0.0.1 via create_connection.
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
            return real_getaddrinfo(host, *args, **kwargs)

        real_create_connection = u_conn.create_connection

        def spy_create_connection(address, *args, **kwargs):
            host, sock_port = address
            connected_to.append(host)
            if host == "93.184.216.34":
                # Redirect the pinned public IP to our local test server.
                return real_create_connection(("127.0.0.1", sock_port), *args, **kwargs)
            if host == "rebinding.example":
                raise AssertionError("adapter re-resolved hostname instead of using pinned IP")
            return real_create_connection(address, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", rebinding_dns)
        monkeypatch.setattr(u_conn, "create_connection", spy_create_connection)
        try:
            body = fetch_mod.fetch_bytes(f"http://rebinding.example:{port}/x")
            assert body == b"safe"
            assert connected_to == ["93.184.216.34"]
        finally:
            srv.shutdown()

    def test_privacy_fetch_uses_guarded_pinned_session(self, tmp_path: Path, monkeypatch):
        captured = {}

        def fake_fetch(url, **kwargs):
            captured["url"] = url
            captured["session"] = kwargs.get("session")
            kwargs["response_headers"]["content-type"] = "image/png"
            return b"\x89PNG\r\n"

        monkeypatch.setattr(privacy_mod, "fetch_bytes", fake_fetch)
        plugin = PrivacyPlugin()
        plugin.load_config({"cache_dir": str(tmp_path / "cache")})
        plugin.on_config(SimpleNamespace(site_url="https://mysite.example/", concurrency=1))
        cache = tmp_path / "cache"
        target = cache / "assets" / "external" / "cdn.example" / "a.png"
        f = privacy_mod.File("assets/external/cdn.example/a.png", str(cache), str(tmp_path / "site"), False)
        f.abs_src_path = str(target)
        f.url = "https://cdn.example/a.png"
        assert plugin._fetch(f, SimpleNamespace(site_dir=str(tmp_path / "site"))) is True
        assert captured["url"] == "https://cdn.example/a.png"
        assert captured["session"] is None


# ---------------------------------------------------------------------------
# privacy.py: '..' and %2e%2e never crash or escape cache root
# ---------------------------------------------------------------------------


class TestPrivacyTraversal:
    @pytest.fixture()
    def plugin(self, tmp_path: Path) -> PrivacyPlugin:
        p = PrivacyPlugin()
        p.load_config({"cache_dir": str(tmp_path / "cache")})
        p.on_config(SimpleNamespace(site_url="https://mysite.example/", concurrency=1))
        return p

    def test_path_from_url_collapses_dotdot_deterministically(self, plugin: PrivacyPlugin):
        u1 = urlparse("https://cdn.example.com/a/../b.png")
        u2 = urlparse("https://cdn.example.com/b.png")
        assert plugin._path_from_url(u1) == "cdn.example.com/b.png"
        assert plugin._path_from_url(u1) == plugin._path_from_url(u2)
        up = urlparse("https://cdn.example.com/../../../../etc/passwd")
        p = plugin._path_from_url(up)
        assert ".." not in p.split("/")
        f = plugin._path_to_file(p, SimpleNamespace(site_dir="/tmp"))
        base = Path(plugin.config.cache_dir).resolve()
        assert base in Path(f.abs_src_path).resolve().parents

    def test_encoded_dotdot_cannot_escape_cache_dir(self, plugin: PrivacyPlugin):
        u = urlparse("https://cdn.example.com/%2e%2e/%2E%2E/escape.png")
        p = plugin._path_from_url(u)
        assert ".." not in p.split("/")
        f = plugin._path_to_file(p, SimpleNamespace(site_dir="/tmp"))
        base = Path(plugin.config.cache_dir).resolve()
        assert Path(f.abs_src_path).resolve().is_relative_to(base)

    def test_img_with_dotdot_does_not_crash_render(self, plugin: PrivacyPlugin, tmp_path: Path, monkeypatch):
        # Simulate offline fetch failing cleanly -> _queue returns None, page survives.
        monkeypatch.setattr(
            privacy_mod, "fetch_bytes", lambda *a, **k: (_ for _ in ()).throw(fetch_mod.FetchError("offline"))
        )
        docs = tmp_path / "docs"
        docs.mkdir()
        initiator = privacy_mod.File("page.md", str(docs), str(tmp_path / "site"), True)
        html = '<img src="https://example.com/icons/../logo.png">'
        page_cfg = SimpleNamespace(site_url="https://mysite.example/", site_dir=str(tmp_path / "site"))
        out = plugin._parse_html(html, initiator, page_cfg)
        assert "https://example.com/icons/../logo.png" in out
        plugin.on_shutdown()

    def test_css_background_with_dotdot_does_not_crash_patch(self, plugin: PrivacyPlugin, tmp_path: Path):
        css_dir = tmp_path / "site" / "assets"
        css_dir.mkdir(parents=True)
        css_file = privacy_mod.File("assets/a.css", str(tmp_path / "docs"), str(tmp_path / "site"), False)
        css_file.dest_uri = "assets/a.css"
        src = Path(css_file.abs_src_path)
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("body { background: url(https://cdn.example.com/a/../b.png); }")
        dest = Path(css_file.abs_dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        plugin._patch(css_file)  # must not raise PluginError

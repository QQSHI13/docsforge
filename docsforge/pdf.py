"""PDF export — renders built HTML pages to PDF via Playwright.

Uses the full build output (Mermaid, KaTeX, TikZ, all rendered), opens
each page in a headless Chromium tab with @media print CSS, and exports
to A4 PDF. Multiple tabs for parallel rendering.

Requires:
    pip install playwright
    # Browser: playwright install chromium, or set PLAYWRIGHT_CHROMIUM_EXECUTABLE
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import urllib.parse
from pathlib import Path

from docsforge.config_defaults import DEFAULT_CONCURRENCY
from docsforge.yaml_utils import yaml_load

log = logging.getLogger(__name__)

# PDF cache schema version — bump to invalidate all cached PDFs.
PDF_CACHE_VERSION = 1

# Rough Chromium headless footprint per tab (MiB) for the memory-based cap.
MEMORY_PER_TAB_MB = 200


def _available_memory_mb() -> int | None:
    """Best-effort estimate of remaining memory in MiB, or None when unknown."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    try:
        pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return pages * page_size // (1024 * 1024)
    except (ValueError, OSError, AttributeError):
        pass
    return None


def _tabs_from_memory(requested: int, memory_per_tab_mb: int = MEMORY_PER_TAB_MB) -> int:
    """Cap the number of parallel Chromium tabs by remaining memory.

    Each tab costs roughly ``memory_per_tab_mb`` MiB; tabs are reduced so the
    build never OOMs. Returns ``requested`` unchanged when memory can't be
    measured, and at least 1 tab otherwise.
    """
    available_mb = _available_memory_mb()
    if available_mb is None:
        return requested
    return max(1, min(requested, available_mb // memory_per_tab_mb))

_DEFAULT_BROWSER_PATHS = [
    # Linux
    "/usr/bin/thorium-browser", "/usr/bin/thorium",
    "/usr/bin/chromium-browser", "/usr/bin/chromium",
    "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
    "/usr/bin/brave-browser",
    # macOS
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    # Windows
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Chromium\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
]

try:
    from playwright.async_api import async_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False


def _find_browser() -> str | None:
    env = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if env and os.path.isfile(env):
        return env
    for path in _DEFAULT_BROWSER_PATHS:
        if os.path.isfile(path):
            return path
    return None


def _is_within(local: Path, base: Path) -> bool:
    """Return True if *local* resolves to a path inside *base*."""
    try:
        local.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _resolve_local_request(url: str, site_path: Path) -> tuple[str, Path | None]:
    """Decide what to do with a local (``file:``) request during rendering.

    Returns ``("continue", None)`` when the URL is already inside the site,
    ``("fulfill", path)`` when it maps onto the site directory, and
    ``("abort", None)`` when it points somewhere else on the machine.

    Pages may contain raw HTML, so an `<iframe src="file:///etc/passwd">` (or
    any other local path) would otherwise be read by Chromium and baked into
    the exported PDF. Root-relative references such as `/assets/main.css`
    resolve against the filesystem root under `file://`, so they are mapped
    back onto the site directory - containment still applies to both.
    """
    parsed = urllib.parse.urlparse(url)
    local = Path(urllib.parse.unquote(parsed.path))
    if _is_within(local, site_path):
        return "continue", None
    mapped = site_path / local.as_posix().lstrip("/")
    if mapped.exists() and _is_within(mapped, site_path):
        return "fulfill", mapped
    return "abort", None


# ---------------------------------------------------------------------------
# PDF cache — mirrors the site build's incremental cache. Stored in the same
# directory as the build cache (<project>/.docsforge/cache/pdf.json), it maps
# each output PDF to the content hash of its built HTML file. A PDF is
# re-rendered only when that HTML hash changed — exactly the pages the
# incremental build itself re-rendered — or when the cache schema / docsforge
# version changed (which can alter the renderer output).
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> dict:
    """Read a JSON file, returning {} when missing or corrupted."""
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        log.warning(f"Corrupted PDF cache: {path}, rebuilding from scratch")
        return {}


def _write_json(path: Path, data: dict) -> None:
    """Write a JSON file atomically (tmp + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(path)


class PdfCache:
    """Content-hash cache for PDF exports, keyed per page like the site cache.

    Uses the built HTML file's hash — the same signal the incremental build
    uses to decide whether a page was re-rendered (unchanged pages are not
    rewritten, so their file hash is stable).
    """

    def __init__(self, project_dir: Path):
        self.path = Path(project_dir) / ".docsforge" / "cache" / "pdf.json"
        self.data = _read_json(self.path)

    def is_fresh(self, pkg_version: str | None) -> bool:
        """True when schema + docsforge versions match, so per-page hashes apply."""
        return (
            self.data.get("version") == PDF_CACHE_VERSION
            and self.data.get("pkg_version") == pkg_version
        )

    def should_render(self, pdf_rel: str, html_hash: str) -> bool:
        """True when the page must be (re)rendered — no cached hash or changed."""
        return self.data.get("files", {}).get(pdf_rel) != html_hash

    def save(self, pkg_version: str | None, files: dict[str, str]) -> None:
        """Persist the per-page hashes atomically."""
        self.data = {
            "version": PDF_CACHE_VERSION,
            "pkg_version": pkg_version,
            "files": files,
        }
        _write_json(self.path, self.data)


def _find_config_in(directory: Path) -> Path | None:
    """Return the docsforge config file in *directory*, if there is one."""
    for name in ("docsforge.yml", "docsforge.yaml"):
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def _resolve_project(docs_dir: str) -> tuple[Path, Path, dict]:
    """Resolve ``(project_dir, site_path, cfg)`` for a PDF export.

    The project root is located through the config file rather than inferred
    from the docs directory name. The old heuristic ("if the directory is
    called `docs`, its parent is the project") broke every site using
    `docs_dir: content`: the site path became `content/site` and the export
    failed with "Site directory not found" right after a successful build.
    """
    docs_path = Path(docs_dir)

    # Prefer a config file next to the cwd (where `docsforge build` ran), then
    # fall back to the docs directory and its parent for programmatic callers.
    candidates = [Path.cwd(), docs_path, docs_path.parent]
    seen: set[Path] = set()
    project_dir = docs_path.parent if docs_path.name == "docs" else docs_path
    cfg: dict = {}
    for raw_candidate in candidates:
        candidate = raw_candidate.resolve()
        if candidate in seen:
            continue
        seen.add(candidate)
        config_path = _find_config_in(candidate)
        if config_path is None:
            continue
        project_dir = candidate
        try:
            # Same loader the engine uses, so `!ENV` tags resolve instead of
            # raising and silently falling back to the defaults. yaml_load
            # takes a stream or a string, not a Path.
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml_load(f) or {}
        except Exception as e:
            log.warning(f"Could not read {config_path}: {e}")
        break

    site_dir = cfg.get("site_dir", "site")
    if not isinstance(site_dir, str):
        site_dir = "site"
    return project_dir, project_dir / site_dir, cfg


def build_pdf(docs_dir: str, output_dir: str = "pdf", **kwargs) -> int:
    """Build the site and export to PDF via Playwright."""
    if not HAS_PLAYWRIGHT:
        log.error("Playwright required. Install: pip install playwright")
        return 1

    project_dir, site_path, cfg = _resolve_project(docs_dir)

    if not site_path.is_dir():
        log.error(f"Site directory not found: {site_path}. Run 'docsforge build' first.")
        return 1

    log.info("Rendering PDFs via Playwright...")
    try:
        # Base tab count: CLI --jobs wins, then the global `concurrency`
        # setting, then the default. Capped by remaining memory so parallel
        # Chromium tabs can't OOM the build.
        requested = kwargs.get("concurrency")
        if requested is None:
            requested = cfg.get("concurrency", DEFAULT_CONCURRENCY)
            if not isinstance(requested, int) or requested < 1:
                requested = DEFAULT_CONCURRENCY
        concurrency = _tabs_from_memory(requested)
        if concurrency < requested:
            log.info(f"Tabs capped by available memory: {concurrency} (requested {requested})")
        cache = PdfCache(project_dir)
        asyncio.run(_render(site_path, Path(output_dir), concurrency, cache))
    except Exception as e:
        log.error(f"PDF export failed: {e}")
        return 1
    return 0


async def _render(site_path: Path, output_path: Path, concurrency: int = 4, cache: PdfCache | None = None) -> None:
    """Render HTML pages to A4 PDF using Playwright with @media print.

    Incremental like the site build: a page is re-rendered only when its
    built HTML changed (or was never exported), and unchanged pages are
    skipped. Per-page hashes are persisted by *cache*.
    """
    from docsforge.cache import FileHasher

    html_files = sorted(site_path.rglob("*.html"))
    if not html_files:
        log.error("No HTML files found")
        return

    import docsforge
    pkg_version = getattr(docsforge, "__version__", None)

    # Global invalidation (schema/docsforge version) forces a full re-render;
    # otherwise compare each page's built HTML hash against the cache.
    fresh = cache is not None and cache.is_fresh(pkg_version)

    output_path.mkdir(parents=True, exist_ok=True)
    total = len(html_files)

    # Orphan cleanup: remove PDFs whose source page no longer exists.
    keep: set[str] = set()
    for html_file in html_files:
        rel = html_file.relative_to(site_path).as_posix()
        keep.add(rel[: -len(".html")] + ".pdf")
    for pdf_file in output_path.rglob("*.pdf"):
        rel = pdf_file.relative_to(output_path).as_posix()
        if rel not in keep:
            log.info(f"  Removing orphan PDF: {rel}")
            pdf_file.unlink(missing_ok=True)

    # Build the work list: only stale pages. Skip hashing entirely on a full
    # re-render (everything is stale anyway).
    todo: list[tuple[Path, str]] = []
    for html_file in html_files:
        rel = html_file.relative_to(site_path).as_posix()
        pdf_rel = rel[: -len(".html")] + ".pdf"
        if (
            fresh
            and not cache.should_render(pdf_rel, FileHasher.hash_file(html_file))
            # The hash alone is not enough: a deleted or half-written PDF
            # would otherwise be reported as up to date and never restored.
            and (output_path / pdf_rel).is_file()
        ):
            continue
        todo.append((html_file, pdf_rel))

    if not todo:
        log.info(f"Pages: {total} ({total} up to date, 0 to render)")
        if cache is not None:
            files = {k: v for k, v in cache.data.get("files", {}).items() if k in keep}
            cache.save(pkg_version, files)
    else:
        if len(todo) < total:
            log.info(f"Pages: {total} ({total - len(todo)} up to date, {len(todo)} to render)")
        else:
            log.info(f"Pages: {total}")

        browser_exe = _find_browser()
        launch_opts = {"args": [
            "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
        ]}
        if browser_exe:
            launch_opts["executable_path"] = browser_exe
            log.info(f"Browser: {browser_exe}")
        log.info(f"Tabs: {concurrency}")

        async with async_playwright() as p:
            browser = await p.chromium.launch(**launch_opts)
            tabs = []

            async def _route(route):
                try:
                    url = route.request.url
                    parsed = urllib.parse.urlparse(url)
                    if parsed.scheme == "file":
                        action, local_file = _resolve_local_request(url, site_path)
                        if action == "continue":
                            # Fulfill from disk rather than route.continue_():
                            # without --allow-file-access-from-files Chromium
                            # refuses file:// subresources via continue_().
                            local_in_site = site_path / Path(
                                urllib.parse.unquote(parsed.path)
                            ).resolve().relative_to(site_path.resolve())
                            if local_in_site.exists() and _is_within(local_in_site, site_path):
                                return await route.fulfill(path=str(local_in_site))
                            return await route.abort()
                        if action == "fulfill" and local_file is not None:
                            return await route.fulfill(path=str(local_file))
                        log.warning(f"Blocked local file outside the site: {parsed.path}")
                        return await route.abort()
                    if parsed.scheme in ("http", "https"):
                        if ".." in parsed.path:
                            return await route.abort()
                        rel = parsed.path.lstrip("/")
                        local = (site_path / rel).resolve()
                        if local.exists() and _is_within(local, site_path):
                            return await route.fulfill(path=str(local))
                except Exception:
                    log.debug("Route handling failed", exc_info=True)
                await route.abort()
                return None

            async def render_one(tab, html_file, pdf_rel, idx):
                pdf_path = output_path / pdf_rel
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                url = html_file.resolve().as_uri()
                try:
                    # "load" is enough — external requests are blocked, local assets
                    # load instantly from the file system.
                    await tab.goto(url, wait_until="networkidle")
                    # Under file:// Material's fetch-based document$ loader does
                    # not mount Mermaid, so load the vendored bundle from disk
                    # and render un-mounted <pre class="mermaid"> blocks via
                    # render(id, textContent) — mermaid.run() reads innerHTML,
                    # which includes the inner <code> tag of superfences output.
                    mermaid_js = site_path / "assets" / "javascripts" / "mermaid.min.js"
                    try:
                        if (
                            await tab.locator("pre.mermaid").count() > 0
                            and not await tab.evaluate("() => typeof window.mermaid !== 'undefined'")
                            and mermaid_js.is_file()
                            and _is_within(mermaid_js, site_path)
                        ):
                            # Disable Mermaid's startOnLoad synchronously as the
                            # global is assigned: the classic CDN bundle schedules
                            # an auto-run that reads innerHTML (including <code>).
                            await tab.evaluate("""() => {
                                Object.defineProperty(window, 'mermaid', {
                                    configurable: true,
                                    set(v) {
                                        if (v && typeof v === 'object') {
                                            v.startOnLoad = false;
                                        }
                                        Object.defineProperty(window, 'mermaid', {
                                            value: v, writable: true, configurable: true,
                                        });
                                    },
                                });
                            }""")
                            await tab.add_script_tag(path=str(mermaid_js))
                            await tab.evaluate("""async () => {
                                if (typeof window.mermaid === 'undefined') return;
                                window.mermaid.startOnLoad = false;
                                await window.mermaid.initialize({ startOnLoad: false });
                                const els = Array.from(document.querySelectorAll('pre.mermaid:not([data-processed])'));
                                for (const [i, el] of els.entries()) {
                                    try {
                                        const code = el.querySelector('code');
                                        const text = (code ? code.textContent : el.textContent) || '';
                                        const res = await window.mermaid.render(`__pdf_mermaid_${i}`, text);
                                        el.setAttribute('data-processed', 'true');
                                        el.innerHTML = res.svg;
                                    } catch (e) { /* keep source on render error */ }
                                }
                            }""")
                    except Exception:
                        log.debug("Mermaid rendering failed", exc_info=True)
                    # Expand tooltips for PDF (show hover content inline)
                    await tab.evaluate("""() => {
                        document.querySelectorAll("[data-md-tooltip], [title]").forEach(el => {
                            const tip = el.getAttribute("data-md-tooltip") || el.getAttribute("title") || "";
                            if (tip) {
                                const s = document.createElement("span");
                                s.textContent = " (" + tip + ")";
                                s.style.cssText = "display:inline;font-size:inherit;color:inherit;";
                                el.appendChild(s);
                                el.removeAttribute("title");
                            }
                        });
                        document.querySelectorAll('.md-tooltip__content, [class*="tooltip"]').forEach(el => {
                            el.style.cssText = "display:inline !important;" +
                                "visibility:visible !important;position:static !important;";
                        });
                    }""")
                    await tab.pdf(
                        path=str(pdf_path), format="A4", print_background=True,
                        margin={"top": "15mm", "bottom": "15mm", "left": "15mm", "right": "15mm"},
                    )
                    log.info(f"  [{idx}/{len(todo)}] {Path(pdf_rel).with_suffix('')}")
                    return True
                except Exception as e:
                    log.warning(f"  [{idx}/{len(todo)}] FAILED {pdf_rel} — {e}")
                    log.debug(f"PDF render failed for {pdf_rel}", exc_info=True)
                    return False

            # Work queue: each tab picks the next file as soon as it finishes
            idx = 0
            rendered_ok: list[str] = []
            async def worker(tab):
                nonlocal idx
                while idx < len(todo):
                    file_idx = idx
                    idx += 1
                    html_file, pdf_rel = todo[file_idx]
                    if await render_one(tab, html_file, pdf_rel, file_idx + 1):
                        rendered_ok.append(pdf_rel)

            context = await browser.new_context()

            async def _close_popup(page):
                # Only window.open() popups have an opener; render tabs come
                # from context.new_page() and must never be closed by this.
                try:
                    if await page.opener() is not None:
                        await page.close()
                except Exception:
                    pass

            # Route at browser-context level so popups/iframes inherit the
            # file:// containment checks, and close any unexpected popup page.
            await context.route("**/*", _route)
            context.on("page", _close_popup)

            try:
                tabs = await asyncio.gather(*[context.new_page() for _ in range(concurrency)])

                for tab in tabs:
                    await tab.emulate_media(media="print")

                await asyncio.gather(*[worker(tabs[i % concurrency]) for i in range(concurrency)])
            finally:
                with contextlib.suppress(Exception):
                    await context.close()
                await browser.close()

        # Persist hashes only for pages that rendered successfully; pages
        # skipped as up-to-date keep their old entries from the previous cache.
        if cache is not None:
            files = {k: v for k, v in cache.data.get("files", {}).items() if k in keep}
            for pdf_rel in rendered_ok:
                html_file = site_path / (pdf_rel[: -len(".pdf")] + ".html")
                files[pdf_rel] = FileHasher.hash_file(html_file)
            cache.save(pkg_version, files)

    log.info(f"\nPDF export complete: {output_path.resolve()} ({total} pages)")

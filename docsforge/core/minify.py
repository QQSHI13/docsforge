"""A DocsForge plugin to minify HTML, JS or CSS files prior to being written to disk.

On by default, opt out with `plugins: [minify: {enabled: false}]`.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from uuid import uuid4

try:
    import minify
except ImportError:  # pragma: no cover - 3.15+ until minify-go ships a wheel
    # `minify-go` publishes per-interpreter wheels (cp310..cp314) with no sdist
    # and no abi3 build, so it is genuinely unavailable on newer CPython. The
    # plugin stays registered and serves unminified output rather than making
    # the whole package unimportable.
    minify = None  # type: ignore[assignment]

from docsforge.config_base import Config
from docsforge.config_defaults import DocsForgeConfig
from docsforge.config_options import Type
from docsforge.core.plugin_base import BasePlugin
from docsforge.pages import Page

EXTRAS: dict[str, str] = {
    "js": "extra_javascript",
    "css": "extra_css",
}

# Per-type minifier: file type -> MIME type for the Go minifier backend.
MINIFIERS: dict[str, str] = {
    "js": "application/javascript",
    "css": "text/css",
}

log = logging.getLogger(__name__)


class MinifyConfig(Config):
    enabled = Type(bool, default=True)


class MinifyPlugin(BasePlugin[MinifyConfig]):
    """Minify HTML, JS and CSS. Enabled unless `enabled: false` is set."""

    @property
    def _enabled(self) -> bool:
        """Resolved `enabled` flag, tolerant of a bare construction.

        Unit tests build the plugin with no config, where `self.config` is a
        plain mapping; treat a missing flag as enabled (the default).
        """
        if isinstance(self.config, dict):
            return bool(self.config.get("enabled", True))
        return bool(getattr(self.config, "enabled", True))

    def __init__(self) -> None:
        # original site-relative path -> minified content
        self._pending_minified: dict[str, str] = {}
        if minify is not None:
            minify.config({})

    @staticmethod
    def _item_path(item) -> str:
        """Return the path string from an extra item (ExtraScriptValue or str)."""
        return str(item.path if hasattr(item, "path") else item).strip()

    @staticmethod
    def _is_within(path: Path, base: Path) -> bool:
        """Return True if *path* is contained within *base* after resolving."""
        try:
            path.resolve().relative_to(base.resolve())
            return True
        except ValueError:
            return False

    def _minify_file_data(self, file_data: str, mediatype: str) -> str:
        """Minify *file_data* with the Go backend for the given MIME type."""
        if minify is None:
            return file_data
        return minify.string(mediatype, file_data)

    def _process_extras(self, file_type: str, config: DocsForgeConfig) -> None:
        """Minify extra JS/CSS files and update config before pages are rendered.

        The minified content is written to disk in on_post_build, after static
        files have been copied to the site directory.  Config paths are updated
        here (before rendering) with a cache-busting query string so the HTML
        references match the file that will exist on disk.
        """
        mediatype = MINIFIERS[file_type]
        extra_key: str = EXTRAS[file_type]
        extra_files = config.get(extra_key, [])
        if not extra_files:
            return

        docs_dir = Path(config["docs_dir"])
        extra_list = config[extra_key]

        for idx, extra_item in enumerate(extra_files):
            file_path = self._item_path(extra_item)
            # Strip a stale cache-busting query string left by a previous
            # build - serve rebuilds re-run on_pre_build on the mutated
            # config, so without this the source path would resolve with
            # "?v=..." appended and never be found. The hash is re-derived
            # below and appended afresh each build.
            file_path = file_path.split("?", 1)[0]
            # Skip absolute/external URLs and empty paths.
            if not file_path or file_path.startswith(("http://", "https://", "//")):
                continue
            src_path = docs_dir / file_path.lstrip("/")
            try:
                src_path = src_path.resolve()
            except (OSError, ValueError):
                log.warning(f"Invalid extra {file_type} path: {file_path}")
                continue
            if not src_path.exists():
                continue
            if not self._is_within(src_path, docs_dir):
                log.warning(f"Extra {file_type} path escapes docs_dir: {file_path}")
                continue

            try:
                file_data = src_path.read_text(encoding="utf-8")
                minified = self._minify_file_data(file_data, mediatype)
                file_hash = hashlib.sha384(minified.encode("utf-8")).hexdigest()[:8]
                site_rel_path = file_path.lstrip("/")
                self._pending_minified[site_rel_path] = minified
                new_path = f"{file_path}?v={file_hash}"
                if hasattr(extra_item, "path"):
                    extra_item.path = new_path
                else:
                    extra_list[idx] = new_path
            except Exception as e:
                log.warning(f"Failed to minify extra {file_type} file {file_path}: {e}")

    def _minify_html_page(self, output: str) -> str | None:
        """Minify HTML page content. Always enabled."""
        if minify is None:
            return output
        # minify-go mangles JS '<' inside inline SVG/MathML <script> and
        # collapses whitespace in style="white-space:pre..." blocks.
        if re.search(r"<(svg|math)\b[\s\S]*?<script\b", output, re.IGNORECASE):
            return output
        saved: dict[str, str] = {}
        prefix = f"ws{uuid4().hex}"

        def _stash(m: re.Match) -> str:
            key = f"{prefix}{len(saved)}x"
            saved[key] = m.group(3)
            return m.group(1) + key

        pattern = re.compile(
            r"(<([a-zA-Z][\w-]*)(?=[^>]*\bstyle\s*=\s*"
            r"(?:\"[^\"]*\bwhite-space\s*:\s*(?:pre|pre-wrap|break-spaces)\b"
            r"|'[^']*\bwhite-space\s*:\s*(?:pre|pre-wrap|break-spaces)\b"
            r"|[^>\s]*\bwhite-space\s*:\s*(?:pre|pre-wrap|break-spaces)\b))[^>]*>)"
            r"([\s\S]*?)(?=</\2\s*>)",
            re.IGNORECASE,
        )
        output = pattern.sub(_stash, output)
        try:
            result = minify.string("text/html", output)
            for key, inner in saved.items():
                result = result.replace(key, inner)
            return result

        except Exception as e:
            # The minifier is a CFFI-loaded native library — a failure must
            # not take down the build; serve the unminified page instead.
            log.warning(f"Failed to minify HTML for a page: {e}")
            return output

    def on_pre_build(self, *, config: DocsForgeConfig) -> None:
        """Prepare minified extra assets and update config before rendering."""
        self._pending_minified.clear()
        if not self._enabled:
            return
        self._process_extras("js", config)
        self._process_extras("css", config)

    def on_post_page(self, output: str, *, page: Page, config: DocsForgeConfig) -> str | None:
        """Minify HTML page before saving to disk."""
        if not self._enabled:
            return output
        return self._minify_html_page(output)

    def on_post_template(
        self, output_content: str, *, template_name: str, config: DocsForgeConfig
    ) -> str | None:
        """Minify HTML template files, e.g. 404.html, before saving to disk."""
        if not self._enabled:
            return output_content
        if template_name.endswith(".html"):
            return self._minify_html_page(output_content)
        return output_content

    def on_post_build(self, *, config: DocsForgeConfig) -> None:
        """Write minified extra JS/CSS files to the site directory."""
        if not self._enabled:
            return
        site_dir = Path(config["site_dir"]).resolve()
        for site_rel_path, minified in self._pending_minified.items():
            dest_path = (site_dir / site_rel_path).resolve()
            if not self._is_within(dest_path, site_dir):
                log.warning(f"Minified file path escapes site_dir: {site_rel_path}")
                continue
            try:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                dest_path.write_text(minified, encoding="utf-8")
            except Exception as e:
                log.warning(f"Failed to write minified file {site_rel_path}: {e}")

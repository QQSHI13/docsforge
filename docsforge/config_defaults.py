from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import IO

from docsforge import config_base as base
from docsforge import config_options as c
from docsforge.emoji import to_svg, twemoji
from docsforge.pages import Page, _AbsoluteLinksValidationValue
from docsforge.yaml_utils import get_yaml_loader, yaml_load

# Default to every available core; override with `concurrency:` in
# docsforge.yml.
#
# Page rendering itself is largely GIL-bound (Markdown conversion is pure
# Python), so it scales poorly on its own — measured on a synthetic 201-page
# site, 1 worker 8.62s vs 4 workers 8.74s. That site was not a git repository,
# which hid the real reason to parallelise: a build in a git repo runs a
# `git log` subprocess per page for the revision date, and subprocess I/O
# releases the GIL, so workers genuinely overlap there. On a real site this
# matters far more than the rendering itself, which is why the default is every
# core rather than one.
DEFAULT_CONCURRENCY = max(1, os.cpu_count() or 1)


class _LogLevel(c.OptionallyRequired[int]):
    # Sentinel level below any normal logger level so that log.log(level, ...)
    # is discarded by isEnabledFor() and effectively suppresses the message.
    SUPPRESS = -2

    levels: Mapping[str, int] = {
        "warn": logging.WARNING,
        "info": logging.INFO,
        "ignore": SUPPRESS,
    }

    def run_validation(self, value: object) -> int:
        if not isinstance(value, str):
            raise base.ValidationError(f"Expected a string, but a {type(value)} was given.")
        try:
            return self.levels[value]
        except KeyError:
            raise base.ValidationError(f"Expected one of {list(self.levels)}, got {value!r}")


class _AbsoluteLinksValidation(_LogLevel):
    levels: Mapping[str, int] = {
        **_LogLevel.levels,
        "relative_to_docs": _AbsoluteLinksValidationValue.RELATIVE_TO_DOCS,
    }


# NOTE: The order here is important. During validation some config options
# depend on others. So, if config option A depends on B, then A should be
# listed higher in the schema.
class _OfflineMode(c.OptionallyRequired[str]):
    """Service-worker / offline caching mode."""

    allowed = ("cache-first", "none")

    def run_validation(self, value: object) -> str:
        if not isinstance(value, str):
            raise base.ValidationError(f"Expected a string, but a {type(value)} was given.")
        if value not in self.allowed:
            raise base.ValidationError(f"Expected one of {list(self.allowed)}, got {value!r}")
        return value


class Announcement(base.Config):
    """Announcement bar contents.

    Populated from the top-level `announce:` key. Sites that need markup beyond
    plain text, a link and an icon can still override the `announce` template
    block via `theme.custom_dir` — that always wins over this config.
    """

    text = c.Optional(c.Type(str))
    """The message to display. Rendered as escaped text, so HTML in it shows up
    literally; use a template override for rich markup."""

    link = c.Optional(c.Type(str))
    """Optional URL. On its own it turns the whole text into the link target."""

    link_text = c.Optional(c.Type(str))
    """Link caption. When set, `text` renders as plain text followed by this
    caption as the link. Ignored when `link` is unset."""

    icon = c.Optional(c.Type(str))
    """Icon name to render before the text, e.g. `material/party-popper`.
    Must name an icon shipped with the theme."""

    style = c.Choice(("default", "warning"), default="default")
    """Banner colors: `default` (footer colors) or `warning`."""


class _Announcement(c.SubConfig[Announcement]):
    """`announce:` accepts either a mapping or a plain string.

    The string form is shorthand for `{text: <value>}` — it covers the common
    case (one line of text, nothing else) without forcing users into nested
    YAML.
    """

    config_class = Announcement

    def run_validation(self, value: object) -> Announcement:
        if isinstance(value, str):
            value = {"text": value}
        elif value is not None and not isinstance(value, dict):
            raise base.ValidationError(
                f"Expected a mapping or a string, but a {type(value)} was given."
            )
        return super().run_validation(value or {})



class DocsForgeConfig(base.Config):
    """The configuration of DocsForge itself (the root object of docsforge.yml)."""

    config_file_path: str = c.Type(str)  # type: ignore[assignment]
    """The path to the docsforge.yml config file. Can't be populated from the config."""

    site_name = c.Type(str)
    """The title to use for the documentation."""

    nav = c.Optional(c.Nav())
    """Defines the structure of the navigation."""
    pages = c.Deprecated(removed=True, moved_to="nav")

    exclude_docs = c.Optional(c.PathSpec())
    """Gitignore-like patterns of files (relative to docs dir) to exclude from the site."""

    draft_docs = c.Optional(c.PathSpec())
    """Gitignore-like patterns of files (relative to docs dir) to mark as draft."""

    not_in_nav = c.Optional(c.PathSpec())
    """Gitignore-like patterns of files (relative to docs dir) that are not intended to be in the nav.

    This marks doc files that are expected not to be in the nav, otherwise they will cause a log message
    (see also `validation.nav.omitted_files`).
    """

    site_url = c.Optional(c.URL(is_dir=True))
    """The full URL to where the documentation will be hosted."""

    site_description = c.Optional(c.Type(str))
    """A description for the documentation project that will be added to the
    HTML meta tags."""
    site_author = c.Optional(c.Type(str))
    """The name of the author to add to the HTML meta tags."""

    theme = c.DocsForgeTheme()
    """The DocsForge theme for the documentation."""

    docs_dir = c.DocsDir(default="docs", exists=True)
    """The directory containing the documentation markdown."""

    site_dir = c.SiteDir(default="site")
    """The directory where the site will be built to"""

    copyright = c.Optional(c.Type(str))
    """A copyright notice to add to the footer of documentation."""

    google_analytics = c.Deprecated(
        message=(
            "The configuration option {} has been deprecated and "
            "will be removed in a future release of DocsForge. See the "
            "options available on your theme for an alternative."
        ),
        option_type=c.Type(list, length=2),
    )
    """set of values for Google analytics containing the account IO and domain
    this should look like, ['UA-27795084-5', 'docsforge.dev']"""

    dev_addr = c.IpAddress(default="127.0.0.1:8000")
    """The address on which to serve the live reloading docs server."""

    use_directory_urls = c.Type(bool, default=True)
    """If `True`, use `<page_name>/index.html` style files with hyperlinks to
    the directory. If `False`, use `<page_name>.html style file with
    hyperlinks to the file.
    True generates nicer URLs, but False is useful if browsing the output on
    a filesystem."""

    repo_url = c.Optional(c.URL())
    """Specify a link to the project source repo to be included
    in the documentation pages."""

    repo_name = c.Optional(c.RepoName("repo_url"))
    """A name to use for the link to the project source repo.
    Default, If repo_url is unset then None, otherwise
    "GitHub", "Bitbucket" or "GitLab" for known url or Hostname
    for unknown urls."""

    edit_uri_template = c.Optional(c.EditURITemplate("edit_uri"))
    edit_uri = c.Optional(c.EditURI("repo_url"))
    """Specify a URI to the docs dir in the project source repo, relative to the
    repo_url. When set, a link directly to the page in the source repo will
    be added to the generated HTML. If repo_url is not set also, this option
    is ignored."""

    extra_css = c.Type(list, default=[])
    extra_javascript = c.ListOfItems(c.ExtraScript(), default=[])
    """Specify which css or javascript files from the docs directory should be
    additionally included in the site."""

    extra_templates = c.Type(list, default=[])
    """Similar to the above, but each template (HTML or XML) will be build with
    Jinja2 and the global context."""

    markdown_extensions = c.MarkdownExtensions(
        builtins=["toc", "tables", "fenced_code"],
        default=[
            "admonition",
            "footnotes",
            "def_list",
            "abbr",
            "attr_list",
            "md_in_html",
            "meta",
            "nl2br",
            "sane_lists",
            "wikilinks",
            {"pymdownx.arithmatex": {"generic": True}},
            "pymdownx.b64",
            "pymdownx.betterem",
            "pymdownx.caret",
            "pymdownx.critic",
            "pymdownx.details",
            {"pymdownx.emoji": {
                "emoji_index": twemoji,
                "emoji_generator": to_svg,
            }},
            "pymdownx.escapeall",
            "pymdownx.extra",
            "pymdownx.fancylists",
            "pymdownx.highlight",
            "pymdownx.inlinehilite",
            "pymdownx.keys",
            "pymdownx.magiclink",
            "pymdownx.mark",
            "pymdownx.pathconverter",
            "pymdownx.progressbar",
            "pymdownx.quotes",
            "pymdownx.saneheaders",
            "pymdownx.smartsymbols",
            "pymdownx.snippets",
            "pymdownx.striphtml",
            "pymdownx.superfences",
            {"pymdownx.tabbed": {"alternate_style": True}},
            "pymdownx.tasklist",
            "pymdownx.tilde",
        ],
        configkey="mdx_configs"
    )
    """PyMarkdown extension names."""

    mdx_configs = c.Private[dict[str, dict]]()
    """PyMarkdown extension configs. Populated from `markdown_extensions`."""

    strict = c.Type(bool, default=False)
    """Enabling strict mode causes DocsForge to stop the build when a problem is
    encountered rather than display an error."""

    remote_branch = c.Type(str, default="gh-pages")
    """The remote branch to commit to when using gh-deploy."""

    remote_name = c.Type(str, default="origin")
    """The remote name to push to when using gh-deploy."""

    extra = c.SubConfig()
    """extra is a mapping/dictionary of data that is passed to the template.
    This allows template authors to require extra configuration that not
    relevant to all themes and doesn't need to be explicitly supported by
    DocsForge itself. A good example here would be including the current
    project version."""

    announce = _Announcement()
    """Announcement bar shown above the header. Accepts a plain string
    (rendered as the message) or a mapping with `text`, `link`, `link_text`,
    `icon` and `style`. A `{% block announce %}` override in
    `theme.custom_dir` takes precedence over this. See `Announcement`."""



    tikz = c.Optional(c.Type(bool))
    """Enable TikZ diagram compilation. Only when explicitly True are .tex files
    in docs_dir compiled to SVG during the build (opt-in for security). Requires
    a LaTeX toolchain (texlive). When False or unset, TikZ compilation is skipped."""

    tikz_preamble = c.Optional(c.ListOfItems(c.Type(str)))
    """Extra LaTeX preamble lines injected into bare TikZ sources (files
    without a \\documentclass), after the default math preamble. Ignored for
    full documents."""

    concurrency = c.Type(int, default=DEFAULT_CONCURRENCY)
    """Maximum number of worker threads for parallel work: Markdown page
    rendering, page building, TikZ compilation, social card generation and
    privacy plugin downloads."""

    plugins = c.Plugins(theme_key="theme", default=[])
    """A list of plugins. Each item may contain a string name or a key value pair.
    A key value pair should be the string name (as the key) and a dict of config
    options (as the value). Core plugins (search, meta, tags, blog, info) are always loaded automatically."""

    privacy = c.Type(bool, default=True)
    """Privacy mode. When enabled, external assets are fetched and inlined
    locally to prevent tracking and ensure offline functionality."""

    class Offline(base.Config):
        mode = _OfflineMode(default="cache-first")
        """Service worker caching mode.
        - `cache-first` (default): a service worker registers and precaches
          every built page and asset, serving them from the cache first for
          instant loads and full offline support.
        - `none`: no service worker is registered and no cache/PWA manifest is
          generated. The site is served purely from the network — zero caching
          by the service worker.
        """

    offline = c.SubConfig(Offline)
    """Service worker and offline-caching behavior. See `Offline`."""

    hooks = c.Hooks("plugins")
    """A list of filenames that will be imported as Python modules and used as
    an instance of a plugin each."""

    watch = c.ListOfPaths(default=[])
    """A list of extra paths to watch while running `docsforge serve`."""

    class Validation(base.Config):
        class NavValidation(base.Config):
            omitted_files = _LogLevel(default="info")
            """Warning level for when a doc file is never mentioned in the navigation.
            For granular configuration, see `not_in_nav`."""

            not_found = _LogLevel(default="warn")
            """Warning level for when the navigation links to a relative path that isn't
            an existing page on the site."""

            absolute_links = _AbsoluteLinksValidation(default="info")
            """Warning level for when the navigation links to an absolute path (starting with `/`)."""

        nav = c.SubConfig(NavValidation)

        class LinksValidation(base.Config):
            not_found = _LogLevel(default="warn")
            """Warning level for when a Markdown doc links to a relative path that isn't
            an existing document on the site."""

            absolute_links = _AbsoluteLinksValidation(default="info")
            """Warning level for when a Markdown doc links to an absolute path (starting with `/`)."""

            unrecognized_links = _LogLevel(default="info")
            """Warning level for when a Markdown doc links to a relative path that doesn't look like
            it could be a valid internal link. For example, if the link ends with `/`."""

            anchors = _LogLevel(default="info")
            """Warning level for when a Markdown doc links to an anchor that's not present on the target page."""

        links = c.SubConfig(LinksValidation)

    validation = c.PropagatingSubConfig[Validation]()

    _current_page: Page | None = None
    """The currently rendered page. Please do not access this and instead
    rely on the `page` argument to event handlers."""

    def load_dict(self, patch: dict) -> None:
        super().load_dict(patch)
        if "config_file_path" in patch:
            raise base.ValidationError("Can't set config_file_path in config")

    def load_file(self, config_file: IO) -> None:
        """Load config options from the open file descriptor of a YAML file."""
        loader = get_yaml_loader(config=self)
        self.load_dict(yaml_load(config_file, loader))


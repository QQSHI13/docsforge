from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import urlsplit

from docsforge.exceptions import BuildError
from docsforge.files import file_sort_key
from docsforge.pages import Page, _AbsoluteLinksValidationValue
from docsforge.structure import StructureItem, rendering_active

if TYPE_CHECKING:
    from docsforge.config_defaults import DocsForgeConfig
    from docsforge.files import Files


log = logging.getLogger(__name__)


class Navigation:
    def __init__(self, items: list, pages: list[Page]) -> None:
        self.items = items  # Nested List with full navigation of Sections, Pages, and Links.
        self.pages = pages  # Flat List of subset of Pages in nav, in order.

        self.homepage = None
        for page in pages:
            if page.is_homepage:
                self.homepage = page
                break

    homepage: Page | None
    """The [page][docsforge.structure.pages.Page] object for the homepage of the site."""

    pages: list[Page]
    """A flat list of all [page][docsforge.structure.pages.Page] objects contained in the navigation."""

    def __str__(self) -> str:
        return "\n".join(item._indent_print() for item in self)

    def __iter__(self) -> Iterator:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)


class Section(StructureItem):
    def __init__(self, title: str, children: list[StructureItem]) -> None:
        self.title = title
        self.children = children
        self.i18n_titles: dict[str, str] = {}

        self.active = False

    def __repr__(self):
        name = self.__class__.__name__
        return f"{name}(title={self.title!r})"

    title: str
    """The title of the section."""

    children: list[StructureItem]
    """An iterable of all child navigation objects. Children may include nested sections, pages and links."""

    @property
    def active(self) -> bool:
        """
        When `True`, indicates that a child page of this section is the current page and
        can be used to highlight the section as the currently viewed section. Defaults
        to `False`.
        """
        override = rendering_active(self)
        if override is not None:
            return override
        return self.__active

    @active.setter
    def active(self, value: bool):
        """Set active status of section and ancestors."""
        self.__active = bool(value)
        if self.parent is not None:
            if value:
                self.parent.active = True
            else:
                # Sibling-aware clear (see Page.active): concurrent builds
                # share section objects, so only clear when nothing underneath
                # stays active.
                siblings = getattr(self.parent, "children", None)
                if siblings is None or not any(
                    getattr(s, "active", False) for s in siblings if s is not self
                ):
                    self.parent.active = False

    is_section: bool = True
    """Indicates that the navigation object is a "section" object. Always `True` for section objects."""

    is_page: bool = False
    """Indicates that the navigation object is a "page" object. Always `False` for section objects."""

    is_link: bool = False
    """Indicates that the navigation object is a "link" object. Always `False` for section objects."""

    def _indent_print(self, depth: int = 0) -> str:
        ret = [super()._indent_print(depth)]
        ret.extend(item._indent_print(depth + 1) for item in self.children)
        return "\n".join(ret)


class Link(StructureItem):
    def __init__(self, title: str | None, url: str):
        self.title = title
        self.url = url
        self.i18n_titles: dict[str, str] = {}

    def __repr__(self):
        name = self.__class__.__name__
        title = f"{self.title!r}" if self.title is not None else "[blank]"
        return f"{name}(title={title}, url={self.url!r})"

    title: str | None
    """The title of the link. This would generally be used as the label of the link."""

    url: str
    """The URL that the link points to. The URL should always be an absolute URLs and
    should not need to have `base_url` prepended."""

    children: None = None
    """Links do not contain children and the attribute is always `None`."""

    active: bool = False
    """External links cannot be "active" and the attribute is always `False`."""

    is_section: bool = False
    """Indicates that the navigation object is a "section" object. Always `False` for link objects."""

    is_page: bool = False
    """Indicates that the navigation object is a "page" object. Always `False` for link objects."""

    is_link: bool = True
    """Indicates that the navigation object is a "link" object. Always `True` for link objects."""


def get_navigation(files: Files, config: DocsForgeConfig) -> Navigation:
    """Build site navigation from config and files."""
    documentation_pages = files.documentation_pages()
    nav_config = config["nav"]
    if nav_config is None:
        documentation_pages = sorted(documentation_pages, key=file_sort_key)
        nav_config = _auto_nav_entries(
            f.src_uri for f in documentation_pages if f.inclusion.is_in_nav()
        )
    items = _data_to_navigation(nav_config, files, config)
    if not isinstance(items, list):
        items = [items]

    # Get only the pages from the navigation, ignoring any sections and links.
    pages = _get_by_type(items, Page)

    # Include next, previous and parent links.
    _add_previous_and_next_links(pages)
    _add_parent_links(items)

    missing_from_config = []
    for file in documentation_pages:
        if file.page is None:
            # Any documentation files not found in the nav should still have an associated page, so we
            # create them here. The Page object will automatically be assigned to `file.page` during
            # its creation (and this is the only way in which these page objects are accessible).
            Page(None, file, config)
            if file.inclusion.is_in_nav():
                missing_from_config.append(file.src_path)
    if missing_from_config:
        log.log(
            config.validation.nav.omitted_files,
            'The following pages exist in the docs directory, but are not '
            'included in the "nav" configuration:\n  - %s',
            "\n  - ".join(missing_from_config),
        )

    links = _get_by_type(items, Link)
    for link in links:
        invalid: str | None = None
        try:
            scheme, netloc, _path, _query, _fragment = urlsplit(link.url)
        except Exception:
            invalid = "invalid"
        else:
            if scheme or netloc:
                invalid = "external"
        if invalid:
            log.debug(f"An {invalid} link to '{link.url}' is included in the 'nav' configuration.")
        elif (
            link.url.startswith("/")
            and config.validation.nav.absolute_links
            is not _AbsoluteLinksValidationValue.RELATIVE_TO_DOCS
        ):
            log.log(
                config.validation.nav.absolute_links,
                f"An absolute path to '{link.url}' is included in the 'nav' "
                "configuration, which presumably points to an external resource.",
            )
        else:
            log.log(
                config.validation.nav.not_found,
                f"A reference to '{link.url}' is included in the 'nav' "
                "configuration, which is not found in the documentation files.",
            )
    return Navigation(items, pages)


# Reserved keys for the explicit nav entry format. Any other dict key is
# treated as the old shorthand `"Title": "path"` format.
_EXPLICIT_NAV_KEYS = frozenset({"title", "path", "children", "i18n"})


_ROMAN_NUMERAL_RE = (
    r"M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})"
)


def _humanize_section_name(name: str) -> str:
    """Humanize a directory name for auto-generated nav sections.

    Mirrors the filename fallback in `Page.title` so section labels read
    like page titles, with one deliberate deviation: standalone Roman
    numerals (`part-i` → "Part I", not "Part i"), which directory naming
    uses heavily and plain `capitalize()` mangles.
    """
    import re

    words = name.replace("-", " ").replace("_", " ")
    if words.lower() == words:
        words = words.capitalize()
    return " ".join(
        w.upper()
        if w and re.fullmatch(_ROMAN_NUMERAL_RE, w, re.IGNORECASE)
        else w
        for w in words.split(" ")
    )


def _auto_nav_entries(src_uris) -> list:
    """Build explicit-format nav entries from file paths.

    Used when `nav:` is absent. Files become `{"path": ...}` entries with
    no title, so `Page.title` resolves frontmatter → H1 → filename lazily
    (no source reads at nav-build time). Directories become sections with
    humanized names. Emitting explicit format avoids the shorthand branch,
    which would label everything with raw filenames, create empty sections
    for files, and spam deprecation warnings.
    """
    tree: dict = {}
    # Input arrives in file_sort_key order (index first, directories last)
    # from get_navigation — preserve it instead of re-sorting.
    for uri in src_uris:
        node = tree
        parts = uri.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = None  # leaf marker: files always terminate a path

    def build(node: dict, prefix: str) -> list:
        entries = []
        for name, child in node.items():
            if child is None:
                entries.append({"path": f"{prefix}{name}"})
            else:
                entries.append({
                    "title": _humanize_section_name(name),
                    "children": build(child, f"{prefix}{name}/"),
                })
        return entries

    return build(tree, "")


def _is_explicit_nav_entry(item: dict) -> bool:
    """Return True if the dict uses the explicit title/path/children/i18n format."""
    return bool(item) and set(item.keys()).issubset(_EXPLICIT_NAV_KEYS)


def _data_to_navigation(data, files: Files, config: DocsForgeConfig):
    if isinstance(data, dict):
        # Explicit format: {title: ..., path: ..., children: ..., i18n: ...}
        if _is_explicit_nav_entry(data):
            title = data.get("title")
            path = data.get("path")
            children = data.get("children")
            i18n_titles = data.get("i18n") or {}
            if not isinstance(i18n_titles, dict):
                raise BuildError(
                    f"A nav entry 'i18n' value must be a dict mapping locales to titles, "
                    f"got {type(i18n_titles).__name__}: {i18n_titles!r}"
                )

            if children is not None:
                if path is not None:
                    raise BuildError(
                        "A nav section entry cannot have both 'path' and 'children': "
                        f"{data!r}"
                    )
                child_nav = _data_to_navigation(children, files, config)
                if not isinstance(child_nav, list):
                    child_nav = [child_nav]
                section = Section(
                    title=title or "",
                    children=child_nav,
                )
                section.i18n_titles = i18n_titles
                return section

            if path is None:
                raise BuildError(
                    f"A nav entry must have either 'path' or 'children': {data!r}"
                )
            item = _path_to_navigation(title, path, files, config)
            item.i18n_titles = i18n_titles
            return item

        # Old shorthand format: {"Title": "path"} or {"Section": [...]}.
        # Still parsed for backwards compatibility, but deprecated.
        log.warning(
            "The shorthand nav format 'Title: path' is deprecated. "
            "Use the explicit format with 'title', 'path', 'children', and 'i18n' keys."
        )
        result = []
        for key, value in data.items():
            if not isinstance(key, str):
                raise BuildError(
                    f"A nav entry key must be a string, got {type(key).__name__}: {key!r}"
                )
            if isinstance(value, str):
                result.append(_data_to_navigation((key, value), files, config))
            elif isinstance(value, (list, dict)):
                child_nav = _data_to_navigation(value, files, config)
                if not isinstance(child_nav, list):
                    child_nav = [child_nav]
                result.append(Section(title=key, children=child_nav))
            else:
                raise BuildError(
                    f"A nav entry value must be a string, list, or dict, "
                    f"got {type(value).__name__}: {value!r}"
                )
        return result
    if isinstance(data, list):
        result = []
        for item in data:
            if isinstance(item, dict):
                if _is_explicit_nav_entry(item):
                    result.append(_data_to_navigation(item, files, config))
                else:
                    if len(item) != 1:
                        raise BuildError(
                            f"A nav dict entry must contain exactly one key, got {item!r}"
                        )
                    key = next(iter(item))
                    if not isinstance(key, str):
                        raise BuildError(
                            f"A nav entry key must be a string, got {type(key).__name__}: {key!r}"
                        )
                    result.extend(_data_to_navigation(item, files, config))
            elif isinstance(item, str):
                result.append(_data_to_navigation(item, files, config))
            else:
                raise BuildError(
                    f"A nav entry must be a string or dict, got {type(item).__name__}: {item!r}"
                )
        return result
    title, path = data if isinstance(data, tuple) else (None, data)
    return _path_to_navigation(title, path, files, config)


def _path_to_navigation(title, path, files: Files, config: DocsForgeConfig):
    if not isinstance(path, str):
        raise BuildError(
            f"A nav entry must be a string, got {type(path).__name__}: {path!r}"
        )
    lookup_path = path
    if (
        lookup_path.startswith("/")
        and config.validation.nav.absolute_links is _AbsoluteLinksValidationValue.RELATIVE_TO_DOCS
    ):
        lookup_path = lookup_path.lstrip("/")
    if file := files.get_file_from_path(lookup_path):
        if file.inclusion.is_excluded():
            log.log(
                min(logging.INFO, config.validation.nav.not_found),
                f"A reference to '{file.src_path}' is included in the 'nav' "
                "configuration, but this file is excluded from the built site.",
            )
        page = file.page
        if page is not None:
            if not isinstance(page, Page):
                raise BuildError("A plugin has set File.page to a type other than Page.")
            return page
        return Page(title, file, config)
    return Link(title, path)


T = TypeVar("T")


def _get_by_type(nav, t: type[T]) -> list[T]:
    ret = []
    for item in nav:
        if isinstance(item, t):
            ret.append(item)
        if item.children:
            ret.extend(_get_by_type(item.children, t))
    return ret


def _add_parent_links(nav) -> None:
    for item in nav:
        if item.is_section:
            for child in item.children:
                child.parent = item
            _add_parent_links(item.children)


def _add_previous_and_next_links(pages: list[Page]) -> None:
    bookended = [None, *pages, None]
    zipped = zip(bookended[:-2], pages, bookended[2:], strict=True)
    for page0, page1, page2 in zipped:
        page1.previous_page, page1.next_page = page0, page2

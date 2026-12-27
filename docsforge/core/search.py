"""Search plugin - full-text search with Marz backend.

Always enabled. Supports multiple languages; CJK is handled natively by
Marz overlapping-bigram indexing, so no word segmentation is needed.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
from html import escape
from html.parser import HTMLParser
from pathlib import Path

import marz

from docsforge import utils
from docsforge.config_base import Config
from docsforge.config_options import Choice, Deprecated, DictOfItems, ListOfItems, Optional, SubConfig, Type
from docsforge.core.plugin_base import BasePlugin

# Default field boosts, mirroring SearchPlugin.on_config.
MARZ_FIELD_BOOSTS = {"title": 1e3, "text": 1e0, "tags": 1e6}

_MARZ_LANGUAGES_CACHE: dict[str, set[str]] = {}


def _marz_lang(code: str) -> str:
    """Map a locale/BCP 47 code to a Marz-supported language.

    Exact match first, then the base tag (`zh-tw`/`zh-TW` → `zh`,
    `pt-BR` → `pt`), then `en`. Marz emits a `UserWarning` and falls back
    to whitespace tokenization for unknown codes — mapping here keeps
    per-locale indices (e.g. `zh-tw` pages) on real segmentation with no
    warning.
    """
    languages = _MARZ_LANGUAGES_CACHE.get("set")
    if languages is None:
        languages = set(marz.languages())
        _MARZ_LANGUAGES_CACHE["set"] = languages
    if code in languages:
        return code
    lowered = code.lower()
    if lowered in languages:
        return lowered
    base = re.split(r"[-_]", lowered)[0]
    if base in languages:
        log.debug(f"Search language '{code}' indexed as '{base}'")
        return base
    log.debug(f"Search language '{code}' unsupported, indexed as 'en'")
    return "en"


def _marz_lang_list(lang) -> list[str]:
    """Normalize a lang setting to the deduped Marz language list.

    Shared by the JSON config and the binary index builder so the
    frontend's `MarzIndex.load(bytes, expected)` assertion compares
    identical strings. Without this, a `zh-tw` locale baked `zh` into the
    index while the JSON advertised `zh-tw`, tripping the mismatch
    fallback on every search load.
    """
    if isinstance(lang, str):
        lang = [lang]
    seen: set[str] = set()
    out = []
    for code in (_marz_lang(c) for c in (lang or ["en"])):
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


# Heading tags that delimit index sections.
HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})

# Reference Marz uses for root ("") entries: refs must not be empty, and no
# real page URL is ever exactly "/". The frontend maps this back to "".
# Keep in sync with MARZ_ROOT_REF in integrations/search/_/index.ts.
MARZ_ROOT_REF = "/"


# Plugin configuration
pipeline = ("stemmer", "stopWordFilter", "trimmer")


class SearchFieldConfig(Config):
    boost = Type((int, float), default=1.0)


class SearchConfig(Config):
    enabled = Type(bool, default=True)
    lang = Optional(ListOfItems(Type(str)))
    separator = Optional(Type(str))
    pipeline = Optional(ListOfItems(Choice(pipeline)))
    fields = DictOfItems(SubConfig(SearchFieldConfig), default={})
    jieba_dict = Deprecated(message="Unsupported option: Marz handles CJK natively")
    jieba_dict_user = Deprecated(message="Unsupported option: Marz handles CJK natively")
    indexing = Deprecated(message="Unsupported option")
    prebuild_index = Deprecated(message="Unsupported option")
    min_search_length = Deprecated(message="Unsupported option")


# Search plugin
class SearchPlugin(BasePlugin[SearchConfig]):
    """Full-text search with Marz backend."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_dirty = False
        self.is_dirtyreload = False
        self.search_index = None
        self.search_indices: dict[str, SearchIndex] = {}
        self._default_locale: str | None = None
        self._locales: list[str] = []
        self._entries_cache: dict[str, dict[str, list[dict]]] = {}
        self._entries_cache_file: Path | None = None
        # src_uris parsed by index_page_entries in the current build.
        # Guards on_page_context against double-indexing pages that were
        # already parsed in parallel during _populate_page.
        self._indexed_this_build: set[str] = set()
        # Per-locale src_uris whose entries changed this build (rebuilt or
        # removed). Drives incremental Marz index updates: only these docs
        # are re-added to the binary index instead of the whole corpus.
        self._changed_uris: dict[str, set[str]] = {}
        # Per-locale previous locations (URL+anchor) of changed pages, captured
        # before their cache slot is overwritten so the incremental Marz update
        # can remove the old docs. Keyed by locale -> src_uri -> [locations].
        self._old_locations: dict[str, dict[str, list[str]]] = {}
        # Locales whose entries were re-derived by re-rendering sources because
        # the persisted cache was missing/empty. Their on-disk `.marz` may be
        # stale even though no page was rebuilt this session, so it must NOT be
        # reused as-is.
        self._recovered_locales: set[str] = set()

    def on_startup(self, *, command, dirty):
        self.is_dirty = dirty

    def on_pre_build(self, *, config):
        """Reset per-build tracking state.

        `serve` reuses one config object via its mtime cache, so this plugin
        instance survives across rebuilds. Without this reset, a page indexed in
        an earlier rebuild stays in `_indexed_this_build` and is never
        re-indexed after an edit, and stale `_changed_uris` entries make the
        incremental Marz update remove docs that are still present.
        """
        self._indexed_this_build.clear()
        self._changed_uris.clear()
        self._old_locations.clear()
        self._recovered_locales.clear()

    def on_config(self, config):
        if not self.config.enabled:
            return

        # Detect i18n configuration.
        i18n_languages = config.get("extra", {}).get("i18n_languages", [])
        if i18n_languages:
            self._default_locale = config["extra"].get("i18n_default_locale")
            self._locales = [lang["locale"] for lang in i18n_languages if lang.get("build", True)]
        else:
            self._default_locale = None
            self._locales = []

        # Load the persisted per-page search-entry cache.
        cache_dir = Path(".docsforge/cache")
        self._entries_cache_file = cache_dir / "search_entries.json"
        self._entries_cache = self._load_entries_cache()

        # Set defaults from theme translations
        if not self.config.lang:
            self.config.lang = [self._translate(config, "search.config.lang")]
        if not self.config.separator:
            self.config.separator = self._translate(config, "search.config.separator")

        if self.config.pipeline is None:
            self.config.pipeline = list(filter(len, re.split(
                r"\s*,\s*", self._translate(config, "search.config.pipeline")
            )))

        # Default field boosts
        if "title" not in self.config.fields:
            self.config.fields["title"] = {"boost": 1e3}
        if "text" not in self.config.fields:
            self.config.fields["text"] = {"boost": 1e0}
        if "tags" not in self.config.fields:
            self.config.fields["tags"] = {"boost": 1e6}

        # Initialize search index/indices
        if self._locales:
            for locale in self._locales:
                idx_config = dict(self.config)
                idx_config["lang"] = [locale]
                self.search_indices[locale] = SearchIndex(**idx_config)
        else:
            self.search_index = SearchIndex(**self.config)

    def _index_for_page(self, page):
        if not self._locales:
            return self.search_index
        locale = getattr(page.file, "i18n_locale", None) or self._default_locale
        if locale is None:
            locale = self._locales[0]
        return self.search_indices.get(locale)

    def on_page_context(self, context, *, page, config, nav):
        if not self.config.enabled:
            return
        # Entry parsing normally happens in _populate_page (parallel, no
        # global lock). Parse here only if this page somehow reached the
        # build without it (exotic flows calling _build_page directly) —
        # the per-build set keeps this from double-indexing.
        locale = self._locale_for_page(page)
        if page.file.src_uri not in self._indexed_this_build:
            self.index_page_entries(page)

        # Tell the frontend which search index this locale page should use.
        context["search_index_url"] = self._search_index_url(locale)

    def index_page_entries(self, page) -> None:
        """Parse a rendered page into search entries (thread-safe).

        Called from _populate_page, which runs in parallel without the
        global plugin lock: this touches only page-local data plus atomic
        appends/sets, so concurrent pages never interfere. Entry order
        across pages is nondeterministic here, but generate_search_index
        sorts by location, keeping output byte-identical.
        """
        if not self.config.enabled:
            return
        index = self._index_for_page(page)
        if index is not None:
            locale = self._locale_for_page(page)
            cache_for_locale = self._entries_cache.setdefault(locale, {})
            # Record the page's previous locations so the incremental Marz
            # update can remove its old docs (keyed by location/anchor, not
            # src_uri) before the new entries overwrite the cache slot.
            old_entries = cache_for_locale.get(page.file.src_uri)
            if old_entries:
                self._old_locations.setdefault(locale, {})[page.file.src_uri] = [
                    e.get("location", "") for e in old_entries
                ]
            new_entries = index.add_entry_from_context(page)
            cache_for_locale[page.file.src_uri] = new_entries
            # Track for incremental Marz update: this page's docs changed.
            self._changed_uris.setdefault(locale, set()).add(page.file.src_uri)
        self._indexed_this_build.add(page.file.src_uri)

    def _locale_for_page(self, page) -> str:
        return getattr(page.file, "i18n_locale", None) or self._default_locale or ""

    def _search_index_url(self, locale: str | None) -> str:
        """Return the search index path relative to site root for the given locale."""
        if not self._locales or locale == self._default_locale or locale is None:
            return "search/search_index.json"
        return f"search/search_index.{locale}.json"

    def _load_entries_cache(self) -> dict[str, dict[str, list[dict]]]:
        """Load the persisted per-page search-entry cache."""
        if self._entries_cache_file is None or not self._entries_cache_file.exists():
            return {}
        try:
            with open(self._entries_cache_file, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def _save_entries_cache(self) -> None:
        """Persist the per-page search-entry cache.

        The temp file is PID-unique: two builds running at once in the same
        project (a build plus a `serve` in another shell) would otherwise
        write the same `.tmp` file and clobber each other's entries.
        """
        if self._entries_cache_file is None:
            return
        self._entries_cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._entries_cache_file.with_name(
            f"{self._entries_cache_file.name}.{os.getpid()}.tmp"
        )
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._entries_cache, f)
            tmp.replace(self._entries_cache_file)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()

    def _file_locale(self, src_uri: str) -> str:
        """Return the locale for a source URI, inferring from filename suffix."""
        if not self._locales:
            return ""
        stem, _ = os.path.splitext(src_uri)
        for locale in self._locales:
            if locale != self._default_locale and stem.endswith(f".{locale}"):
                return locale
        return self._default_locale or ""

    def _current_source_uris(self, config) -> set[str]:
        """Return all Markdown source URIs under docs_dir."""
        docs_dir = Path(config.docs_dir)
        if not docs_dir.exists():
            return set()
        return {
            p.relative_to(docs_dir).as_posix()
            for p in docs_dir.rglob("*.md")
            if p.is_file()
        }

    def _prepare_index_entries(self, index, locale: str, config):
        """Assemble the search index from the entries cache, recovering if needed."""
        cache = self._entries_cache.setdefault(locale, {})

        # Drop entries for deleted sources; track them so the incremental
        # Marz update can remove their docs from the binary index too.
        current_uris = self._current_source_uris(config)
        changed = self._changed_uris.setdefault(locale, set())
        old_locs = self._old_locations.setdefault(locale, {})
        for uri in list(cache.keys()):
            if uri not in current_uris:
                old_locs[uri] = [e.get("location", "") for e in cache[uri]]
                del cache[uri]
                changed.add(uri)


        # If the cache is empty/corrupted, rebuild by re-rendering sources.
        if not cache:
            cache.update(self._recover_entries_for_locale(config, locale, index))
            # The on-disk `.marz` cannot be trusted for this locale: entries
            # were re-derived from source, so the previous binary index may
            # disagree. Force a full rebuild below.
            self._recovered_locales.add(locale)

        index.entries = []
        for entries in cache.values():
            index.entries.extend(entries)

    def _recover_entries_for_locale(self, config, locale: str, index):
        """Re-render Markdown sources for the locale to rebuild search entries."""
        from docsforge.files import InclusionLevel, get_files
        from docsforge.pages import Page

        entries_by_uri: dict[str, list[dict]] = {}
        files = get_files(config)
        for file in files.documentation_pages(inclusion=InclusionLevel.is_included):
            if self._file_locale(file.src_uri) != locale:
                continue
            if not Path(file.abs_dest_path).exists():
                continue
            if file.page is None:
                page = Page(None, file, config)
                file.page = page
            else:
                page = file.page
            page.read_source(config)
            page.render(config, files)
            entries_by_uri[file.src_uri] = index.add_entry_from_context(page)
        return entries_by_uri

    def on_post_build(self, *, config):
        if not self.config.enabled:
            return
        if self._locales:
            for locale in self._locales:
                index = self.search_indices[locale]
                path = os.path.join(config.site_dir, self._search_index_url(locale))
                self._prepare_index_entries(index, locale, config)
                data = index.generate_search_index(prev=None)
                utils.write_file(data.encode("utf-8"), path)
                marz_path = os.path.splitext(path)[0] + ".marz"
                utils.write_file(
                    self._build_marz_for_locale(index, locale, marz_path),
                    marz_path,
                )
        else:
            path = os.path.join(config.site_dir, "search", "search_index.json")
            self._prepare_index_entries(self.search_index, "", config)
            data = self.search_index.generate_search_index(prev=None)
            utils.write_file(data.encode("utf-8"), path)
            marz_path = os.path.join(config.site_dir, "search", "search_index.marz")
            utils.write_file(
                self._build_marz_for_locale(self.search_index, "", marz_path),
                marz_path,
            )
        self._save_entries_cache()

    def _build_marz_for_locale(self, index, locale: str, marz_path: str) -> bytes:
        """Build the Marz binary index, updating incrementally when possible.

        Three cases, cheapest first:

        * **Nothing changed for this locale** — the previous bytes already match
          the entries cache, so return them untouched. This is the common
          incremental build: touching one page of a multi-locale site lands every
          *other* locale here.
        * **Something changed and the old index rehydrates** — apply only this
          build's changed docs via ``IndexBuilder.from_index``/``remove``/``add``.
        * **No usable previous index, or entries were re-derived from source**
          (cache recovery) — full rebuild.

        The delete tracking in ``_prepare_index_entries`` runs before this, so a
        removed source always shows up in ``changed`` and never takes the
        first path.
        """
        changed = self._changed_uris.get(locale) or set()
        recovered = locale in self._recovered_locales
        prev_bytes = None
        try:
            with open(marz_path, "rb") as f:
                prev_bytes = f.read()
        except OSError:
            pass

        # Fast path: no entries changed and none were re-derived from source, so
        # rebuilding would reproduce these exact bytes. Returning them saves the
        # whole from_bytes + build() cost (measured 0.98s for ctf-wiki's zh index).
        if prev_bytes is not None and not changed and not recovered:
            log.debug(f"Reusing unchanged Marz index for locale '{locale}'")
            return prev_bytes

        # No usable previous index, or the entries no longer correspond to it.
        if prev_bytes is None or recovered:
            return index.generate_marz_index()

        old_locs = self._old_locations.get(locale, {})
        new_entries_by_uri = self._entries_cache.get(locale, {})
        removed_refs = []
        added_entries = []
        for src_uri in changed:
            # Remove the page's previous docs (by their old locations).
            removed_refs.extend(
                loc or MARZ_ROOT_REF for loc in old_locs.get(src_uri, [])
            )
            # Add the page's new docs.
            added_entries.extend(new_entries_by_uri.get(src_uri, []))
        return index.generate_marz_index_incremental(
            prev_bytes, removed_refs, added_entries
        )

    def on_serve(self, server, *, config, builder):
        self.is_dirtyreload = self.is_dirty

    def _translate(self, config, value):
        from docsforge.templates import resolve_lang_partial

        env = config.theme.get_env()
        language = "partials/language.html"
        context = {
            "config": config,
            "lang_partial": resolve_lang_partial(
                config.theme.get("language"), config.theme.dirs
            ),
        }
        template = env.get_template(language, None, context)
        return template.module.t(value)


# Search index
class SearchIndex:
    """Search index entry store with Marz binary export."""

    def __init__(self, **config):
        self.config = config
        self.entries = []

    def add_entry_from_context(self, page) -> list[dict]:
        """Parse page content into search entries, returning the new ones.

        New entries are appended to `self.entries` (a single `extend`, safe
        for concurrent pages) and also returned, so callers never slice the
        shared list positionally — concurrent appends from other pages
        would leak into such a slice and duplicate entries across pages.
        """
        search = page.meta.get("search") or {}
        if search.get("exclude"):
            return []

        parser = Parser()
        parser.feed(page.content)
        parser.close()

        new_entries = [
            self.create_entry_for_section(section, page.toc, page.url, page)
            for section in parser.data
            if not section.is_excluded()
        ]
        self.entries.extend(new_entries)
        return new_entries

    def create_entry_for_section(self, section, toc, url, page):
        item = self._find_toc_by_id(toc, section.id)
        if item:
            url = url + item.url
        elif section.id:
            url = url + "#" + section.id

        if not section.title:
            section.title = [str(page.meta.get("title", page.title))]

        title = "".join(section.title).strip()
        text = "".join(section.text).strip()

        entry = {
            "location": url,
            "title": self._strip_zwsp(title),
            "text": self._strip_zwsp(text)
        }

        tags = page.meta.get("tags")
        if isinstance(tags, list):
            entry["tags"] = []
            for name in tags:
                if name and isinstance(name, (str, int, float, bool)):
                    entry["tags"].append(str(name))

        search = page.meta.get("search") or {}
        if "boost" in search:
            entry["boost"] = search["boost"]

        return entry

    def generate_search_index(self, prev):
        config = {
            key: self.config[key]
            for key in ["lang", "separator", "pipeline", "fields"]
        }
        # Advertise the effective Marz languages, not the raw locale tags:
        # the binary index is built with the normalized list, and the
        # frontend asserts `MarzIndex.load(bytes, expected)` against this
        # exact string. A raw `zh-tw` here vs baked `zh` tripped the
        # mismatch fallback on every search load.
        config["lang"] = _marz_lang_list(config.get("lang"))

        if prev and self.entries:
            # Replace all entries belonging to pages that were rebuilt.
            changed_paths = {
                entry["location"].split("#")[0]
                for entry in self.entries
            }
            kept_entries = [
                entry for entry in prev.entries
                if entry["location"].split("#")[0] not in changed_paths
            ]
            self.entries = kept_entries + self.entries

        if prev and not self.entries:
            self.entries = prev.entries

        # Deterministic output order (the build loop can populate entries in
        # non-deterministic order under parallel rendering). Sort by location
        # so the index is byte-reproducible across builds.
        self.entries.sort(key=lambda e: e.get("location", ""))

        data = {"config": config, "docs": self.entries}
        return json.dumps(data, separators=(",", ":"), default=str)

    def _find_toc_by_id(self, toc, id):
        for toc_item in toc:
            if toc_item.id == id:
                return toc_item
            result = self._find_toc_by_id(toc_item.children, id)
            if result is not None:
                return result
        return None

    def _marz_fields(self) -> list[str]:
        """Declared Marz fields for this index (tags only when used)."""
        fields = ["title", "text"]
        if any(e.get("tags") for e in self.entries):
            fields.append("tags")
        return fields

    def _marz_doc(self, entry: dict, fields: list[str]) -> dict:
        """Convert one search entry to a Marz document.

        Shared by the full and incremental builders: Marz rejects a list for
        ``tags``, so the join has to happen in exactly one place.
        """
        location = entry.get("location", "")
        doc = {
            "location": location if isinstance(location, str) and location else MARZ_ROOT_REF,
            "title": entry.get("title") or "",
            "text": entry.get("text") or "",
        }
        if "tags" in fields:
            tags = entry.get("tags")
            doc["tags"] = " ".join(tags) if isinstance(tags, list) else (tags or "")
        return doc

    def _declare_fields(self, builder, fields: list[str]) -> None:
        """Declare ``fields`` on ``builder``, skipping any already present.

        ``IndexBuilder.from_index`` restores the declared fields, and
        re-declaring one raises ``ValueError``.
        """
        declared = set(builder.fields)
        for name in fields:
            if name in declared:
                continue
            builder.field(name, self._marz_boost(
                (self.config.get("fields") or {}).get(name),
                MARZ_FIELD_BOOSTS[name],
            ))

    def generate_marz_index(self) -> bytes:
        """Build a Marz binary index from the current entries.

        Entries are the same raw (unsegmented) documents serialized to
        `search_index.json`; the frontend loads these bytes for retrieval
        and uses the JSON for display data.
        """
        lang = self.config.get("lang") or ["en"]
        if isinstance(lang, str):
            lang = [lang]
        builder = marz.IndexBuilder(",".join(_marz_lang_list(lang)), ref_field="location")

        fields = self._marz_fields()
        self._declare_fields(builder, fields)

        entries = sorted(self.entries, key=lambda e: e.get("location", ""))
        for entry in entries:
            builder.add(self._marz_doc(entry, fields), boost=self._marz_boost(
                entry.get("boost"), 1.0,
            ))
        return builder.build().to_bytes()

    def generate_marz_index_incremental(self, prev_bytes: bytes, removed_refs, added_entries) -> bytes:
        """Update a previously built Marz index with only the changed docs.

        ``removed_refs`` are document references (locations) to drop;
        ``added_entries`` are search entries (the same dicts stored in the
        entries cache) to add. Falls back to a full rebuild when the previous
        index cannot be rehydrated (schema change, corrupt cache) so
        correctness never depends on the cache being present.
        """
        lang = self.config.get("lang") or ["en"]
        if isinstance(lang, str):
            lang = [lang]

        try:
            prev_index = marz.Index.from_bytes(prev_bytes)
            builder = marz.IndexBuilder.from_index(prev_index, ref_field="location")
        except Exception:
            # Could not rehydrate (corrupt, wrong schema): full rebuild.
            return self.generate_marz_index()

        fields = self._marz_fields()
        self._declare_fields(builder, fields)

        for ref in removed_refs:
            with contextlib.suppress(Exception):
                builder.remove(ref)
        for entry in added_entries:
            builder.add(self._marz_doc(entry, fields), boost=self._marz_boost(
                entry.get("boost"), 1.0,
            ))
        return builder.build().to_bytes()

    @staticmethod
    def _strip_zwsp(data: str) -> str:
        """Strip zero-width spaces from indexed text.

        Defensive with Marz: no plugin inserts zero-width spaces any more
        (jieba is gone), but external index-building hooks could. Cheap and
        keeps the serialized JSON free of invisible characters.
        """
        return data.replace("\u200b", "")

    @staticmethod
    def _marz_boost(value, default: float) -> float:
        """Coerce a boost to a finite float Marz accepts, else the default."""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        return number if math.isfinite(number) else default


# HTML parser for search index
class Element:
    """HTML element with attributes."""

    def __init__(self, tag, attrs=None):
        self.tag = tag
        self.attrs = attrs or {}

    def __repr__(self):
        return self.tag

    def __eq__(self, other):
        if isinstance(other, Element):
            return self.tag == other.tag
        return self.tag == other

    def __hash__(self):
        return hash(self.tag)

    def is_excluded(self):
        return "data-search-exclude" in self.attrs


class Section:
    """HTML section with title and text."""

    def __init__(self, el, depth=0):
        self.el = el
        self.depth = depth
        self.text = []
        self.title = []
        self.id = None

    def __repr__(self):
        if self.id:
            return "#".join([self.el.tag, self.id])
        return self.el.tag

    def is_excluded(self):
        return self.el.is_excluded()


# Block-level start tags that implicitly close an open <p> (HTML5).
P_CLOSE_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "details", "dialog", "div",
    "dl", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "li", "main", "nav",
    "ol", "p", "pre", "search", "section", "summary", "table", "ul",
})

# Scope boundaries beyond which an open <p> or <li> is not implicitly closed.
_SCOPE_BOUNDARIES = frozenset({
    "applet", "button", "caption", "html", "marquee", "object", "table", "td", "template", "th",
})
_LIST_BOUNDARIES = frozenset({"table", "td", "th", "caption", "button", "object", "template"})


class Parser(HTMLParser):
    """Parse HTML into sections for search indexing."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.skip_tags = {"object", "script", "style"}
        self._skip_count = 0
        self.keep = {"p", "code", "pre", "li", "ol", "ul", "sub", "sup"}
        self.context = []
        self.section = None
        self.data = []

    def _is_skipped(self):
        """Return True if the current context is inside skipped content."""
        return self._skip_count > 0

    def _open_index(self, tag):
        """Return stack index of the nearest open *tag*, or None."""
        for i in range(len(self.context) - 1, -1, -1):
            if self.context[i].tag == tag:
                return i
        return None

    def _pop_one(self):
        """Pop the innermost open element, keeping skip and tag state balanced."""
        el = self.context.pop()
        if el._skip:
            self._skip_count -= 1
            return

        if self.section is not None and self.section.depth > len(self.context):
            for section in reversed(self.data):
                if section.depth <= len(self.context):
                    self.section.depth = float("inf")
                    self.section = section
                    break

        if el.tag in self.keep and not self._is_skipped():
            data = self.section.title if self.section.el in self.context else self.section.text
            index = el._mark_index
            if index is not None and index < len(data) and data[index] == f"<{el.tag}>":
                for i in range(index + 1, len(data)):
                    if not data[i].isspace():
                        index = len(data)
                        break
                if len(data) > index:
                    del data[index:]
                else:
                    data.append(f"</{el.tag}>")

    def _close_scope(self, tag, boundaries):
        """Implicitly close an open *tag* unless a scope boundary precedes it."""
        for i in range(len(self.context) - 1, -1, -1):
            open_tag = self.context[i].tag
            if open_tag == tag:
                while len(self.context) > i:
                    self._pop_one()
                return
            if open_tag in boundaries:
                return

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in P_CLOSE_TAGS:
            self._close_scope("p", _SCOPE_BOUNDARIES)
        if tag == "li":
            self._close_scope("li", _LIST_BOUNDARIES | {"ul", "ol"})

        if tag in void:
            return
        el = Element(tag, attrs)
        el._mark_index = None
        el._skip = (
            tag in self.skip_tags
            or "data-search-exclude" in attrs
            or attrs.get("class") == "linenodiv"
        )
        if el._skip:
            self._skip_count += 1
        self.context.append(el)

        if tag in HEADING_TAGS:
            depth = len(self.context)
            if "id" in attrs:
                if tag != "h1" and not self.data:
                    self.section = Section(Element("hx"), depth)
                    self.data.append(self.section)
                self.section = Section(el, depth)
                if self.data:
                    self.section.id = attrs["id"]
                self.data.append(self.section)

        if not self.section:
            self.section = Section(Element("hx"))
            self.data.append(self.section)

        if el._skip:
            return
        if tag in self.keep and not self._is_skipped():
            data = self.section.title if self.section.el in self.context else self.section.text
            el._mark_index = len(data)
            data.append(f"<{tag}>")

    def handle_endtag(self, tag):
        for i in range(len(self.context) - 1, -1, -1):
            if self.context[i].tag == tag:
                while len(self.context) > i:
                    self._pop_one()
                return
            # A </p> implicitly closes open inline elements; other end tags do
            # not close across an open <p> boundary (HTML5 adoption rules).
            if self.context[i].tag == "p" and tag != "p":
                return


    def handle_data(self, data):
        if self._is_skipped():
            return

        if "pre" not in self.context:
            data = " " if data.isspace() else data.replace("\n", " ")

        if not self.section:
            self.section = Section(Element("hx"))
            self.data.append(self.section)

        if self.section.el in self.context:
            permalink = False
            for el in self.context:
                if el.tag == "a" and el.attrs.get("class") == "headerlink":
                    permalink = True
            if not permalink:
                self.section.title.append(escape(data, quote=False))
        elif data.isspace():
            if not self.section.text or not self.section.text[-1].isspace() or "pre" in self.context:
                self.section.text.append(data)
        else:
            self.section.text.append(escape(data, quote=False))



# Self-closing tags
void = {
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr"
}

log = logging.getLogger("docsforge.search")

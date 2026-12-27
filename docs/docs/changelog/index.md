## [Unreleased]

### Fixed

- **Mermaid 404 after instant navigation to a diagram page** — `mermaidUrl` was
  emitted as a page-relative path (e.g. `assets/javascripts/mermaid.min.js`) in
  an inline script outside the container that instant navigation replaces.
  Instant-navigating from the homepage to `/diagram-demo/` then resolved the
  script against `/diagram-demo/` and 404'd (and cached the failed script load
  for the session). `mermaidUrl` is now computed as an absolute URL against the
  site's base URL, and script loading resolves URLs against `document.baseURI`.
- **Service worker cache races and stale entries** — un-slashed directory URLs
  (`/guide` for `/guide/`) served HTML without a trailing-slash redirect,
  breaking relative asset URLs; query-string variants (`?v=…`) could be served
  instead of the canonical cached entry; concurrent manifest sync and hover
  prefetch raced `cache.put()` on the same URL; and the new manifest version was
  persisted *before* its files finished syncing, so an interrupted sync never
  retried. Background syncs are now tied to SW lifetime via `event.waitUntil`,
  only `docsforge-*` caches are cleaned on activate, and asset entries are
  stored under canonical queryless URLs.
- **TikZ file-read sandbox on TeX Live 2026** — TeX Live 2026 made the
  `openin_any` configuration setting a no-op, so `-cnf-line=openin_any=p` no
  longer blocks `\input` or `\openin` from reading local files. Where
  available (Linux with bubblewrap user namespaces), LaTeX and SVG converters
  now run inside a filesystem namespace sandbox (`bwrap`) that mounts only
  system toolchain directories read-only and empty tmpfs mounts over `/home`,
  `/root` and `/etc` (except TeX's own config), with a clean environment.
- **TikZ sandbox degrades with a warning — never fails the build** — when
  `bubblewrap` (`bwrap`) is missing (macOS, Windows, slim containers) or cannot
  set up its namespace, TikZ compilation falls back to running LaTeX directly
  with a **scrubbed environment** (no `GITHUB_TOKEN`/secrets), `-no-shell-escape`
  and the 120s timeout, logging one clear warning per build that local TeX
  file reads are not isolated. LaTeX errors *inside* bubblewrap are never
  retried unsandboxed (preventing sandbox-oracle escapes). Documented the
  platform matrix and security trade-offs in `tikz` config docs (en + zh)
  and `SECURITY.md`.

## [13.2.0] — 2026-12-27

### Migration (read before upgrading)

- **TikZ compilation now requires `tikz: true`** — `.tex` files are never
  compiled unless `tikz: true` is set in `docsforge.yml` (security hardening).
  Pre-rendered `.svg` files are unaffected.
- **Mermaid 12 → 13** — diagrams use Mermaid 13's native geometry and SVG
  `<text>` labels and automatically follow Material's palette and accent color
  (switching light/dark themes updates them live). `<b>`, `<i>`, `<br>`, `<sub>`,
  `<sup>` and links render in labels; arbitrary HTML tags like `<span>` now show
  as literal text — use `` "`**bold**`" `` for Markdown labels. `$$…$$` math,
  `fa:` Font Awesome icons and `click` callbacks inside diagrams need Mermaid 13
  optional plugins, which are not bundled.
- **DocsForge Studio requires a trusted workspace** — Studio now declares
  Restricted Mode unsupported and checks `vscode.workspace.isTrusted` before
  probing or running workspace Python, so untrusted repos cannot execute code
  on your machine. In VS Code, click "Trust" on repositories you want Studio
  features in.

### Security

- **TikZ compilation is strictly opt-in and LaTeX file reads are sandboxed** —
  previously `tikz` was unset (`null`) by default, yet the build compiled any
  `.tex` file containing `\begin{tikzpicture}` (or in a `tikz/` directory). TeX's
  `-no-shell-escape` blocks shell commands but not `\openin`/`\input`, so a pull
  request adding a `.tex` file could read local files (such as SSH keys) and
  embed them into the generated SVGs under `site/`. Only `tikz: true` compiles
  now, and `latex`/`pdflatex` run with `-cnf-line=openin_any=p` so TeX cannot
  read files outside its temporary directory.
- **PDF export can no longer exfiltrate local files via popup windows** — PDF
  rendering launched Chromium with `--allow-file-access-from-files` and blocked
  `file://` URLs per tab, leaving `window.open('file:///...')` popups unfiltered
  and readable. The flag is removed, routing is enforced on the browser context,
  and popup pages opened by rendered pages are closed.
- **Build-time URL fetching pins DNS results and blocks CGNAT addresses** — the
  SSRF guard resolved a hostname once to check its IP, then `requests` resolved
  it again for the connection (allowing DNS rebinding to `127.0.0.1` or cloud
  metadata), and `100.64.0.0/10` (Tailscale/carrier-grade NAT) passed the
  internal-IP check. Connections now go to the validated IP while keeping the
  original `Host` header and TLS SNI/certificate verification, and non-global IP
  ranges are refused. The privacy plugin also routes its downloads through the
  pinned fetch session, and external asset URLs containing `..` are normalized
  safely instead of crashing the build.
- **`!!python/name:` YAML tags are restricted to Markdown/DocsForge helpers** —
  previously any module name was imported (with only a hidden debug log for
  non-Markdown modules), so loading a config from an untrusted repo could execute
  Python on import. Tags naming modules outside `markdown`, `pymdownx`,
  `material`, `materialx` and `docsforge` now raise a configuration error before
  importing.
- **The dev server rejects foreign `Host` headers** — `docsforge serve` answered
  requests with arbitrary `Host` values even on `127.0.0.1`, enabling
  DNS-rebinding reads of draft or unlisted pages from a malicious webpage. Only
  localhost/loopback and a specific configured bind host are accepted.
- **DocsForge Studio no longer runs untrusted workspace Python** — Studio
  declared no untrusted-workspace restriction and executed
  `<repo>/.venv/bin/python` (or a workspace `pythonPath` / `rememberedPython`)
  automatically 45s after opening a project (update check) and on icon
  completion. Studio now declares Restricted Mode support
  (`untrustedWorkspaces.supported: false`) and additionally checks
  `vscode.workspace.isTrusted` before probing or running workspace interpreters
  and before running Init. VSIX self-updates now verify the release's published
  `.sha256` checksum over HTTPS before installing.

### Changed

- **Mermaid upgraded from 12.4.1 to 13.0.0** — diagrams now use Mermaid 13's
  native geometry, SVG text labels and much faster rendering engine. Styling
  moves from the removed `themeCSS` option to Material `--mermaid-*` CSS
  variables and small Shadow DOM surface rules, so diagrams adapt instantly
  when switching between light and dark palettes or accent colors without
  re-rendering. Mermaid's classic single-file `mermaid.min.js` bundle (all 34
  first-party diagram types, no lazy chunks) is vendored so offline and
  service-worker caching keep working. Note: in Mermaid 13 arbitrary HTML in
  labels (`<span>`, `<div>`) renders as text (`<b>`, `<br>`, `<i>` and Markdown
  strings still work), and math (`$$…$$`), `fa:` icons and `click` callbacks
  need optional plugins that are not bundled.
- **TikZ compilation now requires `tikz: true`** — previously an unset `tikz`
  compiled `.tex` files containing `\begin{tikzpicture}` (or in `tikz/`)
  automatically. To keep compiling TikZ diagrams in a project that relied on
  that default, add `tikz: true` to `docsforge.yml`. Sites that committed
  pre-generated `.svg` files are unaffected.

### Fixed

- **Dependency refresh** — bumped `sass` to 2.3.0, `ruff` to 0.17.8 and refreshed vendored icon sets (Lucide 1.96, Simple Icons 16.41, Octicons 19.44). Replaced the unmaintained `postcss-inline-svg` PostCSS plugin (2019) with a small in-repo `svg-load` resolver with byte-identical CSS output.

- **PDF export renders Mermaid diagrams** — under `file://` Chromium refused
  page subresources with `route.continue_()` (since local-file access flags were
  removed), so scripts never loaded and PDFs embedded raw Mermaid source code.
  Local site files are now fulfilled directly from disk (containment checked),
  and Mermaid renders from the code block's `textContent` (not `innerHTML` which
  includes `<code>` tags).
- **Excluded or draft pages stayed published in `site/`** — adding a page or
  static file to `exclude_docs` or `draft_docs` and rebuilding incrementally
  left its previously built HTML/asset in `site/`. Orphan cleanup now protects
  only files in the active inclusion set and removes stale outputs when
  `use_directory_urls` changes.
- **Asset optimizer deleted user assets** — files under `assets/images`,
  `assets/fonts` or `.icons` linked only via `<a href>` (downloads) or inline
  handlers were deleted as "unreferenced", `remove_source_maps` deleted every
  `*.map` file (including user data maps), and font-format pruning deleted
  `.svg` files under `fonts` directories. Reference collection now covers all
  `href`/`src` attributes, docs-copied static files are protected, source-map
  removal only touches maps referenced by sibling scripts, and reference
  lookup is no longer quadratic.
- **Incremental cache marked failed, aborted or snippet-included work as up to
  date** — non-strict page render/template errors and strict-mode aborts saved
  new source hashes to cache (so the next build skipped pages whose new HTML
  was never written); snippet includes resolved via
  `pymdownx.snippets.base_path` were not tracked as dependencies; and
  `strict: true` in `docsforge.yml` was overridden by the CLI's default
  `strict=False`. Failed/aborted builds no longer save hashes, snippet
  `base_path` is tracked, and `--strict` defaults to `None` so YAML `strict: true`
  takes effect.
- **Threaded rendering overwrote `config._current_page`** — parallel render
  workers did not re-set the current page before `on_page_markdown` /
  `on_page_content`, and `!relative` YAML tags evaluated during `page.render()`
  outside the lock resolved against another thread's page. Hook calls and
  `!relative` resolution now use the rendering thread's own page.
- **Service worker cache never refreshed on theme/nav/template-only changes** —
  `cache-manifest.json` hashed the Markdown source instead of the built HTML,
  so template, theme or navigation changes produced identical hashes. Manifest
  hashes now hash built files, and the service worker refreshes the manifest in
  the background on normal page navigations (throttled to once per minute)
  rather than only on hard reloads.
- **Preflight check rejected valid configs and plugin instances leaked across
  loads** — `docsforge build`/`serve` ran a separate raw-YAML preflight check
  that failed on `INHERIT:` inheritance and root-absolute `nav` paths; it is now
  informational only, while `load_config()` validates authoritatively, and
  `docsforge check` itself resolves `INHERIT` and skips non-Markdown/absolute
  nav targets. Schema singletons no longer share cached plugin instances or
  leftover warnings across `load_config()` calls, and `null` list/dict options
  with defaults (`extra_javascript: null`, `watch: null`, `hooks: null`) fall
  back to their defaults.
- **Valid YAML crashed with raw `KeyError`/`TypeError`** — `theme` values missing
  `name` (when `custom_dir` is set) or of the wrong type, shorthand nav sections
  with an explicit dict value, blog front matter `hide: toc` / `hide:` /
  `title: 123` / non-dict front matter, and null `social.cards_layout_options:`
  now normalize or raise friendly validation errors instead of tracebacks.
- **File output conflicts and symlink traversal** — `dest_uri` collisions are
  grouped so exactly one included winner survives (no two `INCLUDED` files
  writing the same `index.html`); directory symlinks are deduplicated per
  ancestor chain rather than globally, and symlinks escaping `docs_dir` are
  pruned.
- **URL and anchor validation** — inline `data:image/...` URLs are no longer
  escaped into broken `data%3A...` paths, percent-encoded anchors match DOM ids
  after `urlunquote`, and HTML inside 4-space indented code blocks no longer
  counts as a real page anchor.
- **Search plugin** — regex stripping of `data-search-*` no longer deletes
  matching text inside `<script>` strings and `<code>` samples (removed; the
  parser skips excluded content itself); deleted pages are now removed from
  the incremental `.marz` index; and omitted HTML5 `</p>`/`</li>` tags no longer
  trigger O(n²) stack scans (4,000 unclosed `<p>` tags dropped from ~54s to
  ~0.2s).
- **HTML minifier corrupted inline SVG scripts and `white-space:pre` blocks** —
  pages with `<script>` inside `<svg>`/`<math>` are left unminified, and inner
  text of elements with `white-space: pre`/`pre-wrap`/`break-spaces` inline
  styles is preserved verbatim.
- **i18n nav retitling was quadratic under the global lock** — each locale nav is
  now retitled once per nav build with a prebuilt lookup map instead of per page.
- **Blog links, pagination, slug collisions and front matter** — excerpt anchor
  links and pagination URLs had `get_relative_url` arguments swapped and the
  pager's HTML was autoescaped into visible `<a>` text; both are fixed. Distinct
  categories/authors with colliding slugs (`C++` vs `C`) and posts colliding with
  view or entrypoint paths get distinct paths instead of merging or overwriting
  pages. Tag links now match the disambiguated heading ids (with non-empty
  fallback anchors for punctuation-only tags and no duplicate ids from multiple
  tag directives on one page). Path claiming and post-membership checks are
  O(1)/linear rather than O(n²).
- **Social cards** — card PNG paths strip only the trailing suffix (distinct
  pages no longer overwrite one PNG), missing cards restore into
  `<site_dir>/<cards_dir>/`, absolute `cache_dir` is created unconditionally,
  invalid icon/typography colors raise `PluginError` (honouring `log: true`),
  and `overflow: shrink` uses binary search over font sizes instead of linear
  recursion (~0.8s instead of ~40s on a 2,000-word title).
- **`build_frontend.py --fetch-twemoji`** — added a 30s download timeout and
  validates a staged download before replacing the vendored twemoji directory,
  so a failed fetch no longer wipes the existing SVG set.

- **Link rename, quick-fix and `DocumentLink` ranges** — edits use exact raw
  destination spans (`destStart`/`destEnd`), so `<…>` links, titles, spaces,
  parentheses in labels and badge links rename cleanly without leftover text.
  Quick fixes preserve `#anchor` fragments; `resolveLinkTarget` handles `/root`
  paths from docs root, skips external/protocol-relative URLs, strips `?query`,
  decodes `%20` and rejects exact `..` escapes; and `parseDocsDir` rejects
  absolute paths, drive letters and `..` segments so `docs_dir: /../outside`
  cannot escape the workspace.
- **Folder rename in Explorer** — post-move folder rename derives old→new
  mappings from the new locations and rewrites inbound links from outside the
  folder as well as links inside it, without re-moving files VS Code moved.
- **Multi-root commands and Python settings** — rename commands and auto-rename
  are registered once and routed to the owning workspace folder instead of the
  last registered root winning. `pythonPath` and `rememberedPython` use folder
  resource scoping (`rememberedPython` is now `resource`-scoped).
- **Environment probes, installs and Init** — `runCapture` ignores stderr so
  noisy interpreters cannot deadlock a full pipe, probes have a 15s timeout and
  stdout cap, pip/install/init progress is cancellable and kills the child,
  system-wide `--break-system-packages` installs require modal confirmation,
  venv detection uses `sys.prefix != sys.base_prefix`, and Init targets the
  active or explicitly selected folder rather than an already-configured root.

- **The copyright notice rendered HTML entities literally** — autoescaping
  applied to `config.copyright`, so `Copyright &copy; 2025` reached the page as
  `&amp;copy; 2025` and the browser drew the entity source instead of `©`. The
  configuration reference had documented `&copy;` as supported all along. The
  value comes from the site author's own config, so it is now rendered as
  markup, exactly like other author-supplied strings.
- **A changed favicon or logo stayed stale** — both were referenced at a fixed
  path, so replacing the image never changed the URL. The favicon is the worse
  case: browsers keep icons in a store keyed by URL that ignores HTTP cache
  headers, so it was never refetched at all — not on navigation, and not even
  with a hard refresh. The header logo went stale for as long as the host's
  `max-age` (ten minutes on GitHub Pages, which reuses without revalidating).
  Both URLs now carry `?v=<content hash>`, so changed bytes change the URL.
- **A service worker survived `offline.mode: none`** — turning offline support
  off deleted `sw.js` from the build, but a registration is browser state, not
  a file. A visitor who had loaded the site while caching was enabled kept that
  worker installed and controlling the origin indefinitely, serving everything
  cache-first, which is what made updated assets appear to need a hard refresh.
  Pages now unregister workers scoped inside the site and drop the
  `docsforge-*` caches.
- **The repository block sat flush against the right edge** — the header only
  pads 4px, and the start gutter (16px) comes from the logo button's own margin
  and padding; there was no equivalent on the end side. Below ~1250px viewport
  width — the point where the 1220px grid stops being centered, e.g. beside
  Chrome's vertical tab strip — the module touched the window edge while the
  content column kept its 16px gutter. It now gets a 12px end margin, so
  4 + 12 = 16px, matching the content.
- **Vendored CSS was served without its `.css` extension** — `fetch_bytes`
  copied the response headers into a plain dict, so they kept the wire casing
  (`Content-Type`), while the privacy plugin looked up `content-type` and
  always got `""`. No MIME type meant no extension appended, so the file was
  written as `…/css.c1fcd9e7` and the host served it as
  `application/octet-stream`; the browser then refused it under strict MIME
  checking. A warm cache hid this, because the extension was already on disk.
  Header names are now lowercased on the way into the copy.

## [13.1.0b1] — 2026-10-30

### Security

- **The social plugin fetched card fonts without network guards** — the privacy
  plugin had grown SSRF protections (private/link-local/metadata address
  refusal, per-hop redirect re-checks, an https-downgrade block), but the social
  plugin's font download had none, then fed the bytes to a font parser and
  cached them. Font fetching now goes through the same guarded path.

### Fixed

- **Incremental builds showed wrong nav titles** — `Page.title` prefers
  `_title_from_render`, which only `Page.render()` sets, so in an incremental
  build every page that was *not* re-rendered fell back to a naive `# `-scan
  (or its filename). A rebuilt page therefore labelled its siblings wrongly
  while untouched pages kept the right label: on CTF Wiki 5 of 400 pages
  disagreed, e.g. a setext heading (`工具` on a `====` underline) showed as
  `Others` and an emphasised title lost its markup. Rendered titles are now
  persisted per page and seeded back for pages a build skips; frontmatter
  `title` still wins because it is re-read from source every build. The nav
  signature is also recomputed after rendering, so a cold build no longer
  triggers one wasted full rebuild afterwards.
- **Search index state was never reset between `serve` rebuilds** — `serve`
  reuses one plugin instance (its config is cached by mtime), and the per-build
  tracking sets (indexed pages, changed pages, old locations) were only
  initialised in `__init__`. A page indexed in an earlier rebuild therefore
  stayed in `_indexed_this_build` and was never re-indexed after an edit, and
  stale `_changed_uris` entries made the incremental Marz update delete docs
  that were still present. All four sets now reset in `on_pre_build`.
- **Incremental search-index updates crashed the build** — the incremental
  Marz path re-declared fields that `IndexBuilder.from_index` had already
  restored, which raises `ValueError: field "title" is already declared`. The
  call sat outside the `try`/`except`, so every incremental build died and the
  full-rebuild fallback never ran. The same root cause left two more defects
  in that path: `tags` was passed as a list (Marz requires a string) and a
  field missing from the previous index was never declared. The full and
  incremental builders now share one document/field helper.
- **Non-strict builds still failed on a single bad page** — the page-populate
  stage raised on any render error even without `--strict`, while the write
  stage continued. One broken page now only warns (and is skipped) unless
  `--strict` is set, consistently across both stages.
- **Generated markdown pages crashed the build** — a freshness check called
  `Path(None)` for files with no source on disk. Generated pages are now
  always treated as fresh.
- **Snippet-include pages rebuilt on every incremental build** — the two
  per-page stages resolved the `--8<--` include dependency set from different
  markdown, so the cache kept pruning deps the other stage had just added.
  File deps are now computed once and shared.
- **`INHERIT:` cycles crashed with a stack overflow** — a file inheriting from
  itself (directly or in a cycle) raised `RecursionError`. It now reports a
  clear `ConfigurationError` naming the cycle.
- **Duplicate YAML keys were silently accepted** — `site_name:` twice kept the
  last value with no warning. Duplicate keys are now rejected with a
  `ConfigurationError` naming the file, key and line numbers.
- **`docsforge check` skipped dict-style plugins** — `plugins: [{search: …, tags: …}]`
  validated only the first entry. Every plugin in a mapping is now checked.
- **The privacy plugin could drop adjacent tags** — a tag-matching regex could
  swallow two neighbouring tags (`<img>` next to `<script>`) into one match and
  re-emit only the last, so an image vanished from the built page. Each tag is
  now parsed and preserved exactly once.
- **External images with spaces around `=` were never inlined** — the privacy
  matcher missed `<img src = "…">`, so those requests still leaked visitors'
  IPs to third parties. Whitespace around `=` is now matched.
- **`--jobs`/`--strict` blog pagination built on a discarded side effect** —
  paginated archive/category pages were constructed then thrown away, relying
  on a constructor side effect and leaving them unnamed. The page is now used
  and named directly.
- **Blog post `.meta.yml` merging silently disabled** — the blog plugin looked
  up the meta plugin by a hard-coded entry-point name; if that lookup missed,
  post metadata merging stopped with a confusing "expected created date" error.
  It now falls back to finding the meta plugin by type.
- **A VS Code reload during a build orphaned the build process** — the
  extension's `dispose()` didn't stop an in-flight build child, and on Windows
  the Python process survived every reload. `dispose()` now kills it.
- **`renameAnchor` corrupted headings containing `$`** — the replacement string
  went through `String.replace` substitution, so a title like `A $& B` inserted
  the whole match. A replacement function is used instead.
- **Windows: several Studio features silently never fired** — link targets with
  backslashes never matched, and the document-selector glob treated `\` as an
  escape so every provider was dead on Windows. Paths are normalised and
  `RelativePattern` is used.

### Performance

- **Git revision dates are now opt-in** — every page used to run a
  `git log --follow` subprocess to show "last updated / created". On a
  2,200-commit repo that measured 0.6s per page, so a 771-page build spent
  roughly 475s in git subprocesses — by far the largest cost in a real build,
  and a feature most sites never used (upstream ctf-wiki, whose config this
  behaviour was modelled on, has no git plugin at all). Enable it with
  `extra.git_revision_date: true` when you want the footer; a site without it
  now builds without touching git.
- **Asset-reference scanning uses libxml2 instead of `html.parser`** — the
  asset optimizer re-parses every built HTML page to find asset references, and
  that scan was the largest single cost in a cold build: 6.02s of a 19.4s
  201-page build, 40% once `html.parser`'s internal regexes are counted.
  `_AssetReferenceParser` is now backed by `lxml`'s target interface, which
  streams the same start/end/data events without building a tree. On the 202
  built pages of that site the isolated parse drops from 6.98s to 0.91s
  (7.7x), and the reference lists are identical — 202/202 pages, 25/25 edge
  cases (void and self-closing elements, CDATA in `<style>`, entities, unquoted
  attributes, comments, malformed markup, uppercase tags) and the full built
  site is byte-identical. No wall-clock figure is claimed for the whole build:
  on a shared machine the run-to-run spread (4.4s stdev on a 21s median) is
  larger than the saving, so only the isolated parse measurement is meaningful.
  `html.parser` remains as an automatic fallback if `lxml` cannot be imported.
- **Untouched locales no longer rebuild their whole search index** — on a
  multi-locale site, editing one page made every *other* locale rebuild its
  Marz index from scratch, because an empty change set fell into the
  full-rebuild branch instead of reusing the index already on disk. Measured on
  CTF Wiki (771 pages, 3 locales): the incremental build spent 6.57s in Marz,
  of which 2.66s was that waste. Unchanged locales now return the previous
  bytes untouched. Entry recovery from source still forces a full rebuild,
  since a re-derived cache makes the old index stale.
- **Incremental builds update only the changed search-index docs** — the Marz
  binary search index was rebuilt from scratch on every build, so a one-file
  edit on a large site still paid the full index cost. Changed and removed
  pages are now tracked per locale, the previous `.marz` is rehydrated, and
  only those docs are removed/re-added. On the 771-page CTF Wiki a single-file
  incremental build drops from ~18.5s to ~6.5s. Falls back to a full rebuild
  when there is no usable previous index.
- **`concurrency` now defaults to every CPU core** — the default was
  `cpu_count - 1`. Markdown conversion itself is pure Python and therefore
  GIL-bound, so page rendering alone scales poorly (measured on a synthetic
  201-page site, `concurrency: 1` 8.62s vs `concurrency: 4` 8.74s). That
  benchmark was not a git repository, which hid the real reason to
  parallelise: a build inside a git repo runs a `git log` subprocess per page
  for the revision date, and subprocess I/O releases the GIL, so workers do
  overlap there. On real sites that dwarfs the rendering cost. Still
  configurable via `concurrency:`. Separately, the sidebar highlight now reads
  the rendering page through a thread-local instead of a shared mutable flag.

### Changed

- **`minify` can be turned off** — it was on with no way to opt out. Disable it
  with `plugins: [minify: {enabled: false}]` to keep the generated HTML/CSS/JS
  readable (debugging a layout, diffing output, or measuring the rest of the
  build). It stays on by default.
- **The blog plugin is opt-in** — it was auto-loaded, and it generates a
  `/blog/` entrypoint page even when a site has no posts, so every site grew a
  page it never asked for. Enable it explicitly with `plugins: [blog]`. The
  other five core plugins (meta, tags, info, minify, i18n) plus search still
  load automatically.
- **Studio heading slugs now match the engine exactly** — the extension
  hand-rolled a heading-slug function that had drifted from the real engine
  (it kept CJK, collapsed underscores, and trimmed edge separators, all wrong:
  the engine keeps `_`, ASCII-folds CJK away, and preserves `Foo-` as `foo-`).
  The build now writes `.docsforge/cache/slug-rules.json` with the separator
  and unicode mode **read from the site's actual `toc` config**, so a custom
  `markdown_extensions: [{toc: {separator: "_"}}]` is honoured; a custom
  `slugify` callable sets `predictable: false` so the extension falls back
  instead of trusting rules it cannot reproduce. The extension threads those
  rules through every slug call site, treats `toc.unique()` `_1`/`_2` suffixes
  as valid anchors, and has a parity test pinned to reference vectors on both
  sides (Python `slugger.slugify` is now tested against
  `markdown.extensions.toc.slugify` directly).

- **The two per-page build loops are merged into one pipeline** — the populate
  and write stages each walked every dirty page and each parsed snippet deps.
  They are now a single pipeline with one error policy and one dep-parse pass;
  incremental output is byte-identical.

- **One guarded-fetch helper replaces three drifted copies** — a new
  `docsforge/fetch.py` centralises the SSRF guards, redirect re-checks and size
  caps that privacy and social each had partial local copies of. The dead
  `url_cache.py` (zero callers, weakest guards) is deleted.

- **`cairosvg` is imported lazily by the social plugin** — merely importing the
  plugin cost ~4s because `cairosvg` loaded at module top. The import is now
  deferred to card rendering (~0.6s).

### Removed

- Dead code: `files.py` legacy shims (`src_paths`, `_files`, `_sort_files`,
  `_filter_paths`), `config_base.py` `load_file`/`user_configs`, the duplicated
  dead `get_schema` in both config files, `config_options.py` `RepoURL`,
  `info.py` `_get_exclusion_patterns`, and `url_cache.py`.

### Changed

- **Python 3.10 is no longer supported; the floor is now 3.11** — 3.10 reached
  end of life in October 2026, and upstream Material for MkDocs has dropped it
  too. `requires-python` is now `>=3.11`, and CI tests 3.11, 3.13 and 3.15
  instead of 3.10 and 3.12.

  This also unblocks dependency upgrades that had started requiring 3.11:
  `Markdown` 3.11, `pillow` 13 and `platformdirs` 4.13 all declare
  `requires-python >= 3.11`, so pinning them at 13.0.5 broke installation on
  3.10. Ruff's `target-version` moves to `py311` to match.

  Code that only existed for 3.10 is gone: the `ExceptionGroup` fallback class
  in `docsforge/exceptions.py` (the builtin is always available now), the
  Python 2-era `PY3`/`unicode` shim in `docsforge/paginate.py`, and the
  `"Z"` → `"+00:00"` workaround before `datetime.fromisoformat` in
  `docsforge/git_info.py`, which 3.11 handles natively.

- **`minify-go` is skipped on Python 3.15** — it ships one wheel per
  interpreter (cp310 through cp314) with no sdist and no `abi3` build, so on
  3.15 the package could not be installed at all. The dependency now carries a
  `python_version < '3.15'` marker and the minify plugin serves unminified
  output when the backend is absent, instead of failing at import. HTML, JS and
  CSS are still correct, just not minified. The marker goes away once upstream
  publishes a 3.15 wheel.

## [13.0.5] — 2026-10-28

### Security

- **Blog post `slug` could write outside the output directory** — the slug is
  raw front matter and was interpolated into the post path, then normalized, so
  `slug: ../../../tmp/x` built the page outside `site/`. Generated paths are now
  rejected when they resolve above the docs directory.
- **PDF export followed `file://` requests anywhere on disk** — a page could use
  raw HTML (`<iframe src="file:///etc/passwd">`) to pull local files into the
  exported PDF, because only http(s) URLs were checked. Local requests are now
  limited to the built site, and root-relative assets (`/assets/…`) are mapped
  back onto it — so rendering is unchanged for legitimate pages.
- **The privacy plugin fetched internal addresses** — any external `<img src>`
  is downloaded at build time, so a loopback, RFC1918 or cloud-metadata URL
  (`169.254.169.254`) was fetched on the build machine and the response copied
  into the published site. Non-public addresses are now refused, and every
  redirect hop is re-checked.

### Fixed

- **Two files in different directories could overwrite each other** — the
  destination-collision check was scoped to one directory, so `foo.md` and
  `foo/index.md` both built to `foo/index.html`; the winner depended on thread
  completion order and no warning was printed. Collisions are now detected
  site-wide and reported.
- **`docsforge build --pdf` broke unless `docs_dir` was literally `docs`** — the
  project root was inferred from the directory *name*, so `docs_dir: content`
  looked for `content/site`. Resolution now goes through the config file, and
  `site_dir` is honoured.
- **A deleted PDF was never re-exported** — freshness compared only the page's
  HTML hash, so a removed `pdf/index.pdf` stayed missing while the build
  reported "up to date". The output file's existence is now part of the check.
- **Two posts with the same title silently collapsed into one** — both derived
  the same slug, one page was overwritten, and the index linked both posts to
  it. Duplicate slugs are now disambiguated with a `-2` suffix and a warning.
- **`tags_extra_files` could never be configured** — the option wrapped a config
  option inside `Type`, so setting it raised `TypeError` during config load.
- **`shadow_tags` crashed the build** — tags were compared against a list of
  strings via `Tag.__eq__`, which asserts its operand is a `Tag`.
- **`social: false` in front matter crashed the page** — a scalar `social:` value
  was treated as a mapping. A bare bool now acts as the `cards` override, which
  is what the option was for.
- **`post_readtime_words_per_minute: 0` divided by zero** — the rate was used
  unclamped after passing validation.
- **`!ENV` configs resolved to the wrong `docs_dir` on the `--pdf` and
  dependency-check paths** — those read the file with `yaml.FullLoader`, which
  raises on `!ENV`; the exception was swallowed and the default used instead.
- **Social cards could hang or recurse forever** — Google Fonts requests now
  have shorter timeouts and a size cap, a manifest without font URLs fails as
  "unavailable" instead of a later `FileNotFoundError`, and an empty font
  directory raises instead of calling itself until `RecursionError`.
- **Studio missed every link containing a space** — the link scanner stopped at
  the first space, so `[a](my page.md)` and `[a](<my page.md>)` were invisible:
  renaming left a dead link and no hover, definition or quick-fix fired.
- **The theme template directory was listed twice** — the check compared a
  `Path` against a `str`, so it never matched and every template lookup stat'ed
  the same directory twice.

### Dependencies

- **Python** — `click` 8.4 → 8.5, `Markdown` 3.10 → 3.11, `pymdown-extensions`
  11.0 → 12.3, `backrefs` 8.0 → 8.1, `Pygments` 2.20 → 2.21, `platformdirs`
  4.11 → 4.13, `markupsafe` 3.0.3 → 3.0.4, `marz-search` 0.3.0 → 0.3.1,
  `minify-go` 2.24.17 → 2.24.24; optional extras `pillow` 12 → 13, `cairosvg`
  2.9.0 → 2.9.1, `pypdf` 6.15 → 6.21, `playwright` 1.62 → 1.64. The full suite
  passes against the upgraded set.
- **Frontend** — `katex` 0.19.0 → 0.19.1, `lucide-static` 1.57 → 1.62,
  `simple-icons` 16.35 → 16.36, `@primer/octicons` 19.40 → 19.42,
  `@fortawesome/fontawesome-free` 7.1 → 7.3, `postcss` 8.5.26 → 8.5.32,
  `autoprefixer` 10.6.1 → 10.6.2, `sass` 1.105 → 1.106, `svgo` 4.0 → 4.1,
  `preact` 10 → 11. Vendored KaTeX, Mermaid and the search worker were rebuilt.
- **Tooling** — `ruff` is now pinned to the same version in `pyproject.toml` and
  both workflows (0.17.3); they had drifted to 0.17.0 vs 0.16.6, so a local
  `ruff check` did not match the gate. `eslint` 10.12 → 10.13 and
  `typescript-eslint` 8.71 → 8.72. `typescript` stays on 6.x: 7.0 is available
  but `typescript-eslint` still constrains it to `<6.1.0`.

## [13.0.4] — 2026-10-23

### Added

- **`announce:` config key** — the announcement bar no longer requires a
  `theme.custom_dir` template override. A top-level `announce:` key renders it
  from configuration:

  ```yaml
  announce:
    text: v14 is out
    link: /changelog/
    link_text: see what changed
    icon: material/party-popper
  ```

  A plain string is shorthand for `text`. `style` switches between the default
  (footer) and `warning` colors. `text` is escaped, so rich markup still needs
  an `{% block announce %}` override — which continues to take precedence.

### Changed

- **`announce.dismiss` is now a default feature** — the bundled Material theme
  enables the dismissible announcement bar out of the box, so a site that fills
  the `announce` block gets the “Don't show this again” button without having to
  list the flag. As with every other theme feature, declaring `theme.features`
  replaces the defaults rather than merging into them.

### Fixed

- **Announcement bar docs rendered a literal shortcode** — the customization
  guide's `{% block announce %}` example used `:material-party-popper:`, but
  that block is rendered after Markdown conversion, so the shortcode appeared as
  plain text. The example now includes the icon template directly
  (`{% include ".icons/material/party-popper.svg" %}`), and the page has a
  dedicated “Announcement bar” section covering setup, styling and dismissal.

### Dependencies

- **New icons** — refreshing the vendored sets against the bumped packages adds
  85 icons: `lucide-static` 1.47 → 1.57 (+56, plus 13 redrawn), `@primer/octicons`
  19.38 → 19.40 (+23) and `simple-icons` 16.32 → 16.35 (+6). The Material (MDI)
  and Font Awesome sets are unchanged.
- **KaTeX 0.18.9 → 0.19.0** — carries an upstream breaking change: missing
  character metrics now report through `strict` as `symbolNotInFont`. The theme
  never sets a strict callback, so rendering is unchanged; verified inline,
  display, CJK with `strict: "ignore"` and `ParseError` on unknown commands.
- **Mermaid 12.0.0 → 12.2.0** — the vendored bundle shrinks by ~80 KB
  (5.58 MB → 5.49 MB).
- **Tooling** — `ruff` 0.16.10 → 0.17.0, `typescript-eslint` 8.71.1 → 8.71.2 and
  `@types/node` 26.6.4 → 26.6.5. Build-time only, no runtime effect.

### Docs

- **Positioned as a candidate drop-in replacement** — the README compared
  DocsForge against seven tools at once; that framing competed with a
  recommendation incumbent users had already received. The comparison table is
  gone, the claim is narrowed to MkDocs + Material for MkDocs (whose upstream is
  winding down), and it now leads with the guarantee that makes it checkable.
- **Free migration support, including by email** — if migration breaks anything,
  we fix it for free. The offer has its own section on the support page in both
  languages, with two routes: a GitHub issue for open-source sites, or email
  with `[MIGRATION]` in the subject for anything private.
- **“Zero CDN calls” stated precisely** — it is true for readers and not for the
  build. The docs now separate the two and document `theme.font: false` plus
  `privacy.assets_fetch: false` for builds that must touch the network zero
  times; that combination leaves no external URL in the output at all.



## [13.0.3] — 2026-10-16

### Fixed

- **`extra.pwa.icons` reach the manifest** — the extra-icons branch was
  guarded by `isinstance(extra, dict)`, but `config.extra` is a `Config`
  (a `UserDict`), so the check could never pass. Sites declaring
  `extra.pwa.icons` silently shipped a manifest.json containing only their
  favicon/logo, which left them non-installable. The guards now accept any
  `Mapping`.

## [13.0.2] — 2026-09-23

### Added

- **Privacy patterns match hosts** — `assets_include`/`assets_exclude`
  globs are now tried against the normalized `host/path` and the bare
  hostname, so `*.clouddn.com` excludes a whole host instead of requiring
  path-prefix guessing. Excluded URLs stay remote links, never downloaded.

### Fixed

- **`check` validates nav and extra assets** — `docsforge check` now
  reports nav entries pointing at missing files (errors), pages on disk
  missing from nav, malformed nav entries, and missing relative
  `extra_css`/`extra_javascript` files (warnings). i18n twins
  (`page.xx.md`) are covered by their base entry and never reported.
- **Options-carrying builtins are no longer flagged** — declaring a
  built-in plugin *with options* (e.g. `privacy: {enabled: false}`) no
  longer triggers the redundant-declaration warning, and `check --fix`
  preserves such entries instead of stripping them.
- **Shutdown before serve starts no longer crashes** — Ctrl+C during the
  initial build used to end in `RuntimeError: cannot join thread before
  it is started`; the serve thread is now only joined after starting.
- **One Ctrl+C exits mid-build runs on the first press** — page-render and
  download waits polled unboundedly, parking in lock waits that swallow
  console interrupts on Windows; they now poll on a short interval with
  identical total waits, so one Ctrl+C always lands.
- **Broken external assets link to their real URL and are retried** — a
  page rewrite no longer waits on a background pre-warm download's
  *remote* URL (which produced garbage like `/https://...` in the HTML and
  404s on serve); it joins the running job, falls back to a synchronous
  fetch, and failed URLs are retried on every build (no negative caching).
  Also fixes an executor-construction deadlock when the first external
  asset was submitted from a rewrite.
- **BCP 47 search locales map to supported languages** — per-locale
  search indices used raw locale tags (`zh-tw`, `pt-BR`), which Marz
  indexed with generic whitespace tokenization and warned about. They now
  map to their base language (`zh-tw` → `zh`), keeping real segmentation.

### Fixed

- **Search results highlight full query words** — result snippets used raw
  Marz index terms, which are stemmed (`docsforge` → `docsforg`), marking
  partial words. They now highlight the matched query terms, the same
  mechanism as `?h=` highlighting.
- **Demo tag index renders again** — `tags.md` used a
  `docsforge/themes/material/tags` directive the tags plugin never matches
  (`listings_directive` is `material/tags`), so the page showed only stale
  handwritten sections. It now uses the real directive and drops the manual
  sections the generated listing supersedes.
- **Auto-nav uppercases Roman numerals** — directory sections like `part-i`
  rendered as "Part i". Standalone Roman-numeral words now render uppercase
  ("Part I" … "Part V").
- **Auto-generated nav uses real titles** — without a `nav:` key, pages
  became empty sections labeled with raw filenames (`my-page.md`) plus
  shorthand deprecation warnings. Auto-nav now emits explicit entries so
  page titles resolve frontmatter → H1 → filename, and directories become
  sections with humanized names. The demo site drops its explicit nav and
  exercises this path.
- **Studio update flow leads with information** — when engine and extension
  updates are both available, one dialog shows both versions up front with
  per-channel release notes before any pick; the method pick then executes
  directly. Release notes open in VS Code's Simple Browser (external
  browser as fallback), and extension notes link the real release tag
  (prerelease notes previously pointed at a nonexistent tag).
- **Studio audit fixes** — an unrelated open folder can no longer shadow the
  configured project (init wizard included); cancelling a build resolves
  quietly instead of reporting failure; links and footnotes inside fenced or
  inline code no longer produce diagnostics, jumps, or rewrites; dismissal
  keys and auto-check popups are per-channel freshness aware; offline
  messaging dates the older channel; preview/docs links share the in-editor
  browser fallback; the link picker fixes the exact occurrence; icon caches
  invalidate on interpreter changes; broken explicit interpreters warn once
  and share one validator; `pickLinkFix` is registered; full-document ranges
  use exact positions; caches dispose on deactivate.
- **Update flow asks once** — the remembered install is reused silently;
  the picker appears only with no prior valid choice (the environment
  command still always asks). The "don't ask again" dismissal now
  distinguishes cached from fresh data, up-to-date messaging says when it
  rests on cached versions, a broken explicit `pythonPath` warns once per
  session instead of silently falling through, and dead update-state fields
  are removed.

### Optimized

- **Git dates are cheaper** — every built page used to spawn 3 git
  processes (`rev-parse` + two `log` walks, including a full-history
  `--follow`), costing ~12s of a 19s demo build. Now `rev-parse` runs once,
  one `--follow` walk yields both dates (its first line always equals
  `log -1`, verified across all docs/demo pages), and pages pending render
  are prefetched through a bounded pool. Same per-file git commands, so
  output is identical. Demo full build: 14.9s → 11.9s.
- **Locales no longer crash on filename case** — BCP 47 tags are
  case-insensitive, but the theme translation import was a strict
  `partials/languages/<locale>.html`: configuring `zh-tw` missed the
  shipped `zh-TW.html` and aborted the build. The import now resolves
  Python-side (exact, then case-insensitive, then `en`), with an `en`
  fallback for hand-built render contexts (search/blog translators pass
  the theme language explicitly).

## [13.0.1] — 2026-09-17

### Added

- **Studio pip and install handling** — installs and upgrades add
  `--break-system-packages` automatically on PEP 668 externally-managed
  interpreters (Debian/Ubuntu system Python), `--user` installs keep their
  flag, and every flow asks which DocsForge install to use when several
  interpreters have one (remembered choice pre-selected). The update flow
  asks at most one confirmation per item (quick-pick choices execute
  directly; release notes re-show the same dialog instead of recursing).

### Fixed

- **Parallel builds no longer merge navigation highlights** — concurrent
  page renders shared one nav tree, so templates snapshotted other pages'
  `active` flags mid-render: sibling sections lit up together (old and new
  pages merged in the sidebar) and duplicate sticky section headers
  overlapped each other (46 of 50 pages on an 8-worker build). `active`
  reads during a render now resolve per thread to exactly the rendering
  page, its ancestors, and its locale counterparts — full parallelism
  kept, serial output restored. Covered by a barrier-forced-overlap
  regression test.
- **Locale output stays correct under parallelism** — translated-nav
  highlights are registered explicitly per render, and page templates read
  the page-context locale first instead of the shared config value (which
  could carry another page's locale).
- **Service worker stops stampeding first loads** — the manifest sync pool
  was unbounded (a bookkeeping bug removed the just-added task instead of
  the finished one), so activation fired hundreds of concurrent no-cache
  fetches; manifest refreshes fired on every navigation instead of real
  reloads only. Both fixed; access-time writes no longer block responses,
  and LRU tracking now records URL-string cache keys correctly.
- **Sidebar height clamp rescoped** — the footer-overlap guard applied from
  60em, clipping the full-height nav drawer on tablets; it now applies at
  screen+ for both rails and tablet-landscape for the TOC rail only.
- **build_frontend.py refuses drifted dependencies** — the script used to
  build happily with stale node_modules (older icon artwork, older
  mermaid/wasm) and even overwrote newer vendored sources. It now fails
  fast with a `pnpm install` hint, icon refresh is an explicit
  `--refresh-icons` (normal builds never touch `src/`), output syncs prune
  deletions, and an empty twemoji fetch aborts instead of wiping the set.
- **Studio translation diagnostics replace the check command** — missing
  locale variants and orphan translations are now editor errors on the
  file itself (refreshed with diagnostics, no command to run), so
  `DocsForge: Check Translation Twins` is removed. Editable installs are
  left out of update checks entirely (no engine update is ever offered for
  them). `DocsForge: Open Output` is removed (the Output view stays in the
  sidebar). User-facing wording says translations, not twins.

## [13.0.1b1] — 2026-09-17

### Added

- **Studio page workflows** — `DocsForge: New Page` scaffolds a doc
  (folder defaulting to the active file's directory, optional locale twin
  stubs, textual `nav:` insert with section picker), and `DocsForge: Check
  Translation Twins` lists missing/orphan locale variants with one-click
  stub creation or orphan deletion.
- **Studio completions for anchors, snippets, frontmatter** — `#` inside a
  link completes target-document heading slugs (served by an
  mtime-validated index at `.docsforge/studio/headings.json`),
  `--8<-- "…"` completes sibling and docs-tree files, and frontmatter
  offers engine-backed keys plus `hide:`/`search:` values (custom keys stay
  legal and are never flagged).
- **Studio multi-root servers** — each workspace folder gets its own
  serve/build state and pidfile adoption; commands act on the active
  file's project (with a picker when ambiguous), the status bar names the
  folder, and Open Built Page uses the document's own server.
- **Studio offline update cache** — successful version checks persist to
  global state; offline manual checks reuse the last-seen versions labeled
  cached, and the silent startup check refreshes only the sidebar badge
  from cache instead of notifying.

### Fixed

- **Studio review fixes** — New Page never overwrites an existing
  translation with a stub (skipped twins are reported); rapid double
  serve/build can no longer orphan a server process; build failures reject
  with real errors instead of unhandled rejections; `./` and `../` link
  prefixes complete; Rename Anchor rewrites same-page `[text](#anchor)`
  links; slugs keep CJK (`# 你好` → `你好`); Format Document leaves fenced
  code blocks alone; `docsforge.formatOnSave` is honored via will-save;
  Rename Document rejects escaping paths; ambiguous quick fixes ask instead
  of guessing; mixed fresh/cached update rounds are labeled per channel;
  dashed prereleases with local metadata parse; go-to-definition and hover
  use the link under the cursor; Stop Server no longer hijacks to cancel
  builds; pidfile PIDs must be numeric and diagnostics paths stay inside
  the docs dir. Locales also match case-insensitively (`pt-BR`).
- **Second Studio review pass** — `:icon:` completions resolve through the
  workspace interpreter's installed package (no longer always empty in user
  projects), plus frontmatter `icon:` values; cached offline versions are
  display-only instead of offering doomed updates; snippet completion scans
  the whole cached file list; explicit errors when no folder is open;
  update checks share serve's project resolution; anchor completion is
  case-insensitive with deduped titles; formatOnSave reads document-scoped
  config; frontmatter skips the closing `---` and snippet completion is
  suppressed in fenced code; scaffold folder validation is segment-wise.

### Fixed

- **Studio engine updates for beta/editable installs** — the extension
  truncated `13.0.0b3` to `13.0.0`, so a beta checkout looked current and
  only the extension update was ever offered. Pre-release segments are now
  preserved for comparison, editable installs (`pip install -e .`) are
  detected via `direct_url.json` and never silently replaced by pip (the
  prompt names the checkout and offers an explicit replace), user-site
  installs keep the `--user` flag on upgrade, and failed upgrades print the
  manual retry command.

## [13.0.0] — 2026-09-15

### Highlights

DocsForge 13 is a correctness and performance major. Everything below
shipped across the 13.0.0b1–b3 betas (see those entries for the full
per-fix detail); since b3 only the updater messaging fix and a Studio
docs rewrite landed.

- **Parallel incremental builds that converge** — page rendering actually
  uses `concurrency` now, snippet-include pages no longer rebuild forever,
  static copies are incremental, and manifests are compare-before-write.
- **Chinese navigation correctness** — own homepage, prev/next chains,
  preserved `i18n_titles`, per-page descriptions no longer clobbered.
- **Offline-proof assets** — one Google Fonts fetch per build with local
  font fallback, atomic file writes, missing outputs restored, social
  cards no longer deleted as "unused".
- **Calmer serve and CLI** — interruptible rebuilds, 404s logged as info,
  friendlier help/check/setup output.
- **Self-updating Studio extension** — engine + VSIX updates from the
  palette, sidebar, or a silent startup check, with pre-release opt-in.

### Behavior changes

- Non-default-locale pages keep their own frontmatter/H1 titles and
  descriptions; nav-label translations no longer rewrite them.
- Dev-server 404 request logs moved from error to info level.
- Pre-release versions are excluded from update checks unless
  `docsforge.includePrereleases` is enabled.

## [13.0.0b3] — 2026-09-15

### Added

- **Studio update check in the sidebar** — the Actions view has a
  Check for Updates item (plus a title-bar button) that shows the available
  versions inline once a check finds something newer.

## [13.0.0b2] — 2026-09-15

### Added

- **Studio can update itself** — new `DocsForge: Check for Updates` command
  compares the installed engine (PyPI) and extension (GitHub releases)
  against the latest versions, upgrades the engine with pip in the same
  interpreter setup, and downloads + installs a newer VSIX with a reload
  prompt. A silent startup check (45 s delay, once per version, off via
  `docsforge.autoCheckUpdates`) notifies only when something is newer, and
  `docsforge.includePrereleases` opts betas into the check.

## [13.0.0b1] — 2026-09-15

### Changed

- **Mermaid vendored asset upgraded from 11.17 to 12.0** — ELK is now the
  bundled layout engine upstream, `</br>` is treated as a line break in
  labels, and DocsForge pins the mermaid-11 appearance (`layout: dagre`,
  `theme: default`, `look: classic`) so existing diagrams keep their look;
  per-diagram front matter overrides still win. The IIFE grows ~600 kB
  gzipped (ELK inlined — counted in the precache manifest), and the CDN
  fallback URL bumps to `mermaid@12`. Verified: all nine core diagram types
  (flowchart, sequence, class, state, ER, gantt, pie, mindmap, journey)
  render in Chromium with the pinned config, and `mermaid.initialize()`
  accepts DocsForge's config unchanged.

### Fixed

- **Missing outputs are restored instead of staying gone** — cached social
  cards absent from the site (deleted by older optimizer revisions or by
  hand) are copied back in `on_post_build`; they used to stay missing
  forever on incremental builds because up-to-date cards are skipped and
  only rebuilt pages copy. A post-optimization pass now does the same for
  every other expected static output with a live source, while pages
  (rebuilt when their output is missing) and optimizer-managed directories
  (deliberate pruning) are never touched.
- **Social cards no longer deleted as "unused assets"** — card PNGs are
  referenced only via absolute same-origin `og:image`/`twitter:image` meta
  tags, which the reference scanner neither collected (no `meta` handling)
  nor resolved (absolute URLs were dropped as external). The cleanup then
  deleted every generated card in the same build. Meta image/video/audio
  references are now collected and same-origin absolute URLs resolve
  site-relative (foreign origins stay excluded); the reference cache is
  keyed by origin so build/serve scans can't leak into each other.
- **Help output tweaks** — no emoji, no examples block, and command blurbs
  shortened to fit instead of truncating mid-word.

- **Dev-server 404s are info, not errors** — every missing file (typo'd
  links, favicon probes, drafts) used to log a red `ERROR` line; 404s now
  log at info level (other 4xx warn, 5xx stay errors). The log prefix also
  no longer paints the `-` separator red/yellow along with the level name.
- **Friendlier CLI output** — `docsforge --help` shows examples and a
  colorful command list, `docsforge check` reports with green/red/yellow
  status lines and hints, and the setup wizard uses color for its banner,
  steps, errors, and summary.

- **Builds survive slow or blocked networks** — the social plugin retried an
  unreachable Google Fonts host once per page (94 serial connect-timeout
  cascades, one error per page, minute-long stalls). Timeouts are unchanged,
  but each family is now fetched at most once per build: on failure cards
  render with a best-effort local font (other cached families first, then
  system fonts matched by style) after a single warning, and the next build
  retries the fetch. Only when no local font exists at all do pages build
  without cards. Card/layer pools also shut down without waiting on stuck
  network workers, so a single Ctrl-C stops the build promptly instead of
  needing a second one.

- **Parallel page builds actually run in parallel** — `_build_page` held one
  shared lock across template rendering and file writes, so `concurrency`
  was a no-op. The lock now covers only shared state (`page.active`,
  `config._current_page`, `get_context` git-meta writes, plugin hooks);
  rendering and atomic writes run outside it. `active` clearing is
  sibling-aware and `_current_page` is re-asserted per hook, so concurrent
  builds no longer flicker each other's sidebar highlight.
- **Snippet-include pages converge on incremental builds** — freshness checks
  used plugin-only deps while the cache recorded snippet deps, so any
  `--8<--` page rebuilt forever; empty dep lists were also dropped. Both
  check paths now compute snippet deps up front and share them with
  `update_cache`, which persists empty lists and prunes removed deps.
- **Incremental I/O no longer churns** — static files copy with `dirty=True`
  and size+mtime_ns comparison, theme/extra/manifest outputs are
  compare-before-write, orphan scans exclude generated outputs (`assets/`,
  sitemap, search index, PWA files) and consult known `dest_uri`s, and all
  file/cache writes are atomic (tmp + `os.replace`).
- **Chinese nav correctness** — locale navs use their own homepage (not the
  English object), get their own prev/next chain, preserve `i18n_titles` on
  translated and fallback pages (including already-materialized pages),
  no longer clobber per-page descriptions or rewrite doc titles from nav
  labels, recompute locale titles idempotently, and highlight fallback
  entries by `src_uri`.
- **Social, search, tags and minify robustness** — card layer dispatch is
  lock-guarded (no sentinel deadlock), font downloads time out and pools are
  created only when enabled, missing `</head>` no longer corrupts output,
  search exclusion tracks element identity (nested same-tag `div`s stay
  excluded), tag listing IDs are regex-escaped with correct fragment
  handling, `?v=` hashes survive serve rebuilds, and meta files sort once
  with `/`-normalized paths.
- **Serve rebuilds are interruptible and race-free** — `KeyboardInterrupt` /
  `SystemExit` re-raise instead of being swallowed, rebuild flags mutate
  under lock, bind retries use `errno.EADDRINUSE`, custom `site_dir`s are
  ignored by path (not a hardcoded `site`), wildcard hosts probe loopback,
  privacy downloads drain until quiescent with errors surfaced, oversized or
  undecodable assets are skipped safely, the config cache keys on
  `(mtime_ns, size)`, shutdown joins the observer, and `check --fix` writes
  atomically.

- **Config loading no longer stalls ~13s on the emoji index** — the twemoji
  index builder rebuilt the set of all known names once per vendored icon
  file (O(N²) over ~10k SVGs), blocking every fresh `build`/`serve`/`check`
  invocation with no output. Taken names are now tracked incrementally;
  cold load dropped to well under a second with identical results.

- **Reference docs no longer swallow headings and diagrams into code blocks**
  — the `markdown` example fences in the diagrams, content-tabs,
  admonitions, lists, creating-your-site, publishing usage, and
  troubleshooting pages used triple backticks while containing triple-backtick
  inner fences, so the outer block closed early and the following headings,
  tables, and live diagrams rendered as code. The outer fences are now
  quadruple backticks (English and Chinese twins fixed together).

- **Translated tabs keep their icons on incremental builds** — the tab-bar
  icons come from each section index page's front-matter `icon`, but only
  default-locale sources were preloaded before template rendering, so a
  rebuilt Chinese page outside setup/reference lost the setup/reference/home
  icons. Locale nav sources are now preloaded too, and the navigation
  signature covers locale titles and icons so zh-only changes rebuild
  correctly.

- **Interrupting `serve` during the initial build no longer hangs** — the
  privacy download pool had no shutdown hook, so Ctrl-C left network threads
  alive and the interpreter blocked joining them until every download timed
  out. The pool is now cancelled on shutdown (and reaped on the next
  `on_config`), HTTP responses are always closed, page-build executors cancel
  queued work on interrupt, the cache-invalidate message prints once instead
  of twice, and an unversioned partial cache reports as `unversioned` rather
  than `v0`. Long first builds also log `Rendering N pages...` /
  `Writing N pages...` so slow progress is distinguishable from a hang.

## [12.5.7] — 2026-08-22

### Added

- **Ruff lint gate in CI and release** — `ruff check` now runs as its own job
  in both the CI and release workflows, and the release is blocked on it, so a
  correctness regression cannot ship. The gate covers both correctness
  (pyflakes, bugbear, pylint errors) and style (pycodestyle, isort,
  pep8-naming, pyupgrade, flake8-simplify and friends): DocsForge no longer
  tracks upstream ProperDocs / Material for MkDocs, so the tree is held to one
  consistent house style — double quotes, a 120-column limit, sorted imports,
  no relative imports beyond the parent package. Every ignored rule and
  per-file exemption is justified in `[tool.ruff.lint]` in `pyproject.toml`. A
  new `pip install -e '.[dev]'` extra installs the exact pinned ruff version CI
  enforces.

### Fixed

- **The template parity gate now catches added files** — CI verified the
  committed `docsforge/templates` tree against a fresh `build_frontend.py` run
  with `git diff --exit-code`, which reports modified and deleted files but is
  blind to new ones. A dependency that *adds* assets (such as a `lucide-static`
  bump shipping nine new icons) left them untracked and still passed, so the
  committed tree silently drifted from the build output. Untracked build output
  is now a CI failure that names the exact files to add.

- **A VS Code typings bump can no longer break the release** — the CI `studio`
  job compiled, linted and tested the extension but never packaged it, while
  `vsce package` enforces constraints the compiler does not — notably that
  `@types/vscode` never exceeds `engines.vscode`. Because packaging only ran in
  the release workflow, *after* the tag and the PyPI publish, such a bump would
  have produced a published release with no `.vsix` attached. CI now packages
  the extension, and `@types/vscode` is pinned to the `engines.vscode`
  compatibility floor rather than tracked by Dependabot.

- **Dev-server path containment is now a tested boundary** — the live-reload
  server's directory-traversal guard was correct but inline, undocumented and
  entirely untested: the one place where a request path becomes an `open()`
  call had no regression net. It is now `_resolve_within_root()`, a single
  documented method that returns `None` rather than a path when a request would
  escape the site root, with an explicit rejection of any `..` surviving
  normalization as defense in depth. Eight unit tests pin the boundary against
  traversal, percent-encoded traversal, root-prefix sibling directories
  (`/site` vs `/sitezz`), escaping symlinks, and absolute paths that would
  otherwise hijack `os.path.join`. No behavior change: every path that resolved
  before still resolves, and every path that was blocked is still blocked.

- **Social cards no longer leak between builds** — `SocialPlugin.manifest` was
  a class attribute that instance code mutated, so every plugin instance shared
  one dict and card entries accumulated across rebuilds within a single
  `docsforge serve` session. It is now per-instance.

- **Translated pages keep their index-page identity** — a translation sibling
  such as `index.zh.md` was treated as a regular page instead of an index
  page, so on multi-language sites the top navigation tabs lost their icons
  in non-default languages (the icon comes from the tab's index page), and
  translated section indexes were not merged into their section with
  `navigation.indexes`. Translation siblings now share the default file's
  stem identity, so `index.zh.md` behaves exactly like `index.md`.
- **`privacy` no longer crashes when a symlink cannot be created** — on
  filesystems without symlink support (notably Windows without developer
  mode) the fallback path that writes the downloaded asset directly read
  `res.content`, which raises `RuntimeError: The content for this response was
  already consumed` because the download had already been streamed to enforce
  the size limit. The already-streamed bytes are now written instead.
- **PWA manifest and `theme-color` carry a real color** — both emitted the
  Material palette *name* (e.g. `teal`) where a CSS color is required, so the
  browser ignored the value and no theme color was applied. Palette names are
  now resolved to their actual hex color, with literal CSS colors passed
  through unchanged.
- **Builds work on Python 3.10** — a parallel page-render failure raised
  `ExceptionGroup`, a 3.11+ builtin, so on 3.10 (which `requires-python`
  allows) the error handler itself raised `NameError` and masked the real
  build error. A compatible fallback is used below 3.11.
- **TikZ compilation cannot hang the build** — every LaTeX and SVG-converter
  invocation now runs under a timeout (120s, overridable with
  `DOCSFORGE_TIKZ_TIMEOUT`). A malformed diagram that put TeX into an
  interactive prompt previously blocked the build forever, since the
  compilation runs inside a thread pool the build waits on.
- **TikZ compile counters are thread-safe** — the compiled/skipped counters
  and the content-hash map were mutated from the compile thread pool without
  synchronization, so the reported counts could be wrong and hash entries
  could be lost, causing unchanged diagrams to recompile on the next build.
- **Stale build caches are discarded on format change** — `CACHE_VERSION` was
  never compared against the stored version, so a cache written by an older
  format revision was read back as if current. It is now invalidated when the
  format changes.
- **`cache.invalidate()` clears every cache file** — `validation.json` was
  missing from the list, so link/anchor validation data survived an
  invalidation. All cache files now come from a single source of truth.
- **`docsforge fix` backs up your config** — the auto-fix rewrote
  `docsforge.yml` through `yaml.dump`, silently discarding comments, blank
  lines and quoting style. It now writes a `.bak` copy first and says so.
- **Social card manifest errors no longer swallow interrupts** — a bare
  `except` around the manifest read caught `KeyboardInterrupt`, so Ctrl-C
  during that read was ignored.

## [12.5.6] — 2026-08-20

### Added

- **Offline mode toggle** — a new `offline.mode` config option lets you switch
  the service worker off entirely. The default `cache-first` mode is unchanged
  (service worker registers, precaches every page and asset, and serves from
  cache first for offline support). Setting `offline.mode: none` skips the
  service worker entirely: no `sw.js`, no `cache-manifest.json`, no
  `manifest.json`, and pages carry no registration code or manifest link — the
  site is served purely from the network.

### Fixed

- **Theme signature is location-independent** — the theme template signature
  used absolute file paths, so the same templates installed at a different
  path (e.g. GitHub Actions Python toolcache updates, or a reinstall into a
  new environment) produced a different signature and invalidated the whole
  build cache on every CI run, defeating incremental builds. The signature
  now hashes template contents with paths relative to each theme directory,
  so identical templates always yield the same signature regardless of where
  they are installed.

## [12.5.5] — 2026-08-20

### Added

- **File sizes in `cache-manifest.json`** — the manifest now ships a `sizes`
  map with the exact byte count of every built file. The service worker uses
  it (plus the response's `Content-Length`, measured from the body when
  missing) to account quota evictions at their real size instead of the old
  guessed 5 MiB per entry.

### Changed

- **Service worker quota eviction is exact** — when the browser cache is
  full, the SW evicts least-recently-used entries until the actually-freed
  bytes (measured, not estimated) cover the required space plus a
  proportional 10%-of-quota margin, then retries. The old flat 20 MiB free
  margin is gone. Evicted entries are removed from the persisted
  previous-files list, so a file that was evicted is never falsely recorded
  as cached — the next sync re-fetches it instead of skipping it.
- **Manifest sync is budget-aware** — the background sync now checks the
  free space reported by `storage.estimate()` before downloading: every
  changed file reserves a flat 20 MiB of budget (the usage estimate lags
  behind in-flight writes), and the sync stops once the budget is exhausted
  instead of downloading files that would only be evicted again. Files that
  don't fit are cached on demand when actually visited. A single resource
  larger than the whole quota is never cached.

### Fixed

- **Safari (and any small-quota browser) no longer thrashes** — previously
  the sync downloaded the whole manifest, hit the quota wall, evicted the
  just-cached files, and recorded them as cached anyway; offline coverage
  silently degraded to a few tail files. Now the sync stops early and the
  tracked-file list stays truthful.
- **TikZ diagram cache is content-based** — unchanged diagrams are now
  skipped by hashing the effective source (tex plus preamble) instead of
  comparing file mtimes. Git checkouts and CI cache restores bump every
  mtime, which previously recompiled all diagrams on every build; edits to
  `tikz_preamble` now also correctly trigger recompilation (mtime never
  noticed preamble changes).
- **Theme signature is content-based** — a full rebuild is triggered by
  actual template content changes instead of stat (mtime/size) differences.
  Reinstalling the docsforge package or restoring a CI cache stamps fresh
  mtimes on identical theme templates; previously that invalidated the
  whole build cache on every CI run, defeating incremental builds.

## [12.5.4] — 2026-08-18

### Added

- **Twemoji SVGs vendored** — the full twemoji set (4,000+ emojis, pinned
  to `jdecked/twemoji` v17.0.3, the maintained fork of the archived
  `twitter/twemoji`) ships inside the package. Unicode emojis
  (`:smile:`, `:us:`) are now inlined locally at build time, so no CDN
  (jsdelivr/maxcdn) is referenced anymore — falling back to the CDN only
  for codepoints missing from the vendored set.
- **License files shipped with bundled assets** — Mermaid (MIT) and KaTeX
  (MIT) licenses travel alongside the bundled scripts, and the lunr
  stemmer modules ship their MPL-1.1 license (the license must accompany
  the code in all cases).
- **Docker image runs as non-root** — the image now creates a `docsforge`
  user (uid 1000) and drops privileges (`USER docsforge`).
- **TikZ default math preamble** — bare diagram sources (no `\documentclass`)
  are now auto-wrapped in a standalone document with `amsmath`, `amssymb`,
  `tikz`, `pgfplots`, `tikz-cd` and `tkz-euclide` preloaded, so a diagram is
  just the `tikzpicture` body. New `tikz_preamble` config option injects extra
  preamble lines. `texlive-fonts-recommended` (amssymb/amsfonts) added to the
  Docker image — pgfplots, tikz-cd and tkz-euclide already ship in
  `texlive-pictures`.
- **TikZ SVGs embed fonts** — `dvisvgm` no longer runs with `--no-fonts`, so
  diagram text stays selectable and searchable; it falls back to outlined
  paths only when the TeX fonts are unavailable.
- **TikZ compilation no longer times out** — the fixed 60-second per-step
  limit is removed; large or slow diagrams (pgfplots surfaces, heavy
  `foreach` loops) compile for as long as they need.

### Changed

- **Global `concurrency` setting** — new top-level `concurrency` key
  (default: CPU count − 1) sizes every parallel pool: Markdown page
  rendering, page building, TikZ compilation, social card generation and
  privacy downloads. The plugin-level `concurrency` options of `social` and
  `privacy` are removed — set `concurrency:` at the top level instead
  (breaking; plugin-level usage now warns).
- **PDF export tabs are memory-capped** — the base tab count comes from
  `--jobs`, else global `concurrency` (default CPU count − 1), and is capped
  by remaining memory (≈200 MiB per Chromium tab) so parallel rendering
  can't OOM the build.
- **`scripts/fetch_twemoji.py` merged into `build_frontend.py`** — refresh
  the vendored twemoji set with `python build_frontend.py --fetch-twemoji`
  (pinned tag), then a normal build syncs it into `docsforge/templates/`.
- **Migration scripts now served from the docs site** — `migrate.sh`,
  `migrate.ps1` and `migrate.py` live in the docs content and are copied
  into the built site (docsforge copies static files from `docs_dir`), so
  the one-liners are now:

  ```bash
  curl -fsSL https://qqshi13.github.io/docsforge/migrate.sh | bash
  ```

  ```powershell
  irm https://qqshi13.github.io/docsforge/migrate.ps1 | iex
  ```

  The scripts download `migrate.py` from the same site
  (`https://qqshi13.github.io/docsforge/migrate.py`) instead of the raw
  GitHub URL, and the getting-started migration guide now documents the
  automatic one-liner (was: "no automatic migration command").

## [12.5.3] — 2026-08-17

### Added

- **One-line migration scripts**: `curl | bash` (Unix) and `irm | iex`
  (PowerShell) convert an existing `mkdocs.yml` / `properdocs.yml` /
  `zensical.toml` to `docsforge.yml` automatically — navigation, theme,
  plugins, and extensions. Warns about anything it can't migrate
  (third-party plugins, `INHERIT`, hooks) and prints a report with contact
  info (email + issues).
- **`!!python/name:` tag support** in config loading — mkdocs configs
  commonly use `slugify: !!python/name:pymdownx.slugs.uslugify`; such
  configs (e.g. OI-wiki's) now parse and round-trip cleanly.
- **SECURITY.md** — private vulnerability reporting (GitHub advisory or
  email), supported-version policy.
- **Support page** (en + zh) with the migration one-liner, support channels,
  and a "what to include" checklist.
- **Sidebar navigation icons** on every docs page (Material set, en + zh).

### Changed

- **minify backend is now the Go minifier** (`minify-go`, wheels built from
  `tdewolff/minify` by our own cron workflow, incl. macOS arm64): the
  maintained forks (min-html, min-js, csscompress) are consolidated into one
  dependency. HTML pages now also minify inline `<style>`/`<script>` blocks;
  SVG default-valued attributes (e.g. `preserveAspectRatio="xMidYMid meet"`)
  are stripped, non-default values and case-sensitive names (`viewBox`) are
  preserved. Note: musllinux/Alpine is unsupported by the Go binding
  (c-shared `.so` cannot be dlopen'd on musl).
- **`paginate` vendored** into the package (`docsforge/paginate.py`) —
  another dormant dependency (2017) removed from the install.
- README: migration one-liner added; broken `install.sh`/`install.ps1`
  references fixed (the Studio extension ships as a release `.vsix`).

### Fixed

- Config parsing in `docsforge check` / CLI / PDF now routes through the
  docsforge YAML loader, so `!!python/name:` tags no longer crash config
  discovery.
- Migration script: `theme.name: null` (local-theme setups) defaults to
  `material`; external nav links are dropped with a hint (docsforge nav is
  internal-only).

## [12.5.2] — 2026-08-12

### Added

- **Blog RSS/Atom feeds**: the blog plugin now generates
  `feed_rss_created.xml`, `feed_rss_updated.xml`, and `feed_atom.xml` into
  the built site on every build (drafts excluded) — no more hand-maintained
  feed files. Disable with `plugins: [blog: {feed: false}]`.
- **Docs reference expansion**: 9 previously undocumented config keys
  (`exclude_docs`, `draft_docs`, `not_in_nav`, `extra_templates`, `tikz`,
  `hooks`, `watch`, legacy `remote_branch`/`remote_name`), `social` + `i18n`
  plugin option tables, a Lucide icon section, social-cards plugin docs, and
  the zero-config `extra.i18n_languages` form (en + zh).

### Fixed

- **Blog entrypoint stayed stale on incremental builds**: adding, editing, or
  removing a post did not re-render the blog index when the entrypoint's own
  source was unchanged. New `on_page_deps` plugin event + dependency-set
  change detection keep blog views fresh; no-op builds still skip.
- **Duplicate built-in plugin loading**: declaring a built-in plugin
  (`plugins: [blog: {...}]`) loaded a second auto-loaded instance with
  default config because the dedup check compared the un-namespaced name
  against the namespaced instance counter. Every declared core plugin was
  silently duplicated — now deduplicated correctly.
- **Demo content**: stale "31 extensions / 7 plugins" claims corrected;
  `i18n` added to the plugin list in the launch post.

### Changed

- **Dependency floor raised to current releases**: click 8.4.2, Jinja2 3.1.6,
  Markdown 3.10.3, PyYAML 6.0.3, watchdog 6.0.0, pymdown-extensions 11.0.1,
  backrefs 8.0, Pygments `>=2.20.0` (its `default` style output matches the
  committed `pygments.css`), and all other runtime deps; extras include
  playwright 1.62.0, pypdf 6.15.0, pillow 12.3.0, cairosvg 2.9.0.

## [12.5.1] — 2026-08-12

### Added

- **Incremental PDF export cache**: `docsforge build --pdf` now skips pages
  whose built HTML is unchanged since the last export (per-page content
  hashes in `.docsforge/cache/pdf.json`, the same mechanism as the site
  build). A single edited page re-renders only itself; orphaned PDFs are
  removed; only successfully rendered pages are recorded as cached.
- **`on_build_done` hook event**: runs once at the very end of a successful
  build — after page rendering, link/anchor validation, `on_post_build`
  plugins, asset optimization, PWA manifest + service worker generation, and
  the cache save — so hooks can inspect or post-process the final build
  output (e.g. `sw.js`, `cache-manifest.json`). Skipped when the build is
  aborted in strict mode.

### Changed

- **E2E tests honor `PLAYWRIGHT_CHROMIUM_EXECUTABLE`**: browser launch sites
  now use the same env var as `docsforge.pdf`, so a system browser can run
  the e2e suite locally without Playwright's bundled Chromium. Unset, the
  suite falls back to the bundled browser (CI) and skips gracefully when
  neither is available.

### Fixed

- **Docs corrections**: plugin count (8 core auto-load + social opt-in) and
  Markdown extension count (36 default + 3 built-ins) now match the engine;
  TikZ claims corrected (`.tex` files compiled at build, requires a LaTeX
  toolchain); stale "Insiders" references removed from the migration guide
  (mkdocs-material is migrating to Zensical); zh changelog backfilled for
  12.2.0–12.4.0; broken zh self-anchor fixed; icon counts corrected
  (16,500+ icons across five families).
- **Example-site integration test** pointed at the pre-12.5.0 `examples/site`
  path and silently skipped — now runs against `examples/sites/docsforge-demo`.
- **Demo site**: three new blog posts (TikZ diagrams, suffix-mode i18n,
  DocsForge Studio diagnostics); removed an orphaned page; `latex-equations.md`
  added to the nav; TikZ figures now resolve correctly.

## [12.5.0] — 2026-08-11

### Added

- **DocsForge Studio** (VS Code extension, `studio/`): renamed from
  `vscode-docsforge`. Full editor intelligence without a language server —
  diagnostics from the build's `validation.json` (broken links/anchors,
  footnotes), outline, folding, definition (ctrl+click), hover with
  broken-link notices, completion (`:material-`/`:lucide-` icons + doc
  paths), Find All References, and "Rename Document"/"Rename Anchor" that
  rewrite every inbound link (anchor-aware, translation-aware — renaming a
  `.zh` file renames its base + all locale variants). Explorer renames are
  intercepted automatically. "Fix all broken links (N)" code action, open
  link target, "Open Built Page" at the serve URL, format-on-save
  (opt-in), output panel inside the sidebar view.
- **Python environment management** in Studio: detects an interpreter
  (setting → remembered venv → `.venv` → PATH), checks pip + docsforge,
  offers venv / user / global installs.
- **Apache-2.0 license**: switched from LGPL-3.0-or-later; `NOTICE` with
  upstream attribution (ProperDocs/MkDocs BSD-2, Material MIT, icons).
- **Vendored KaTeX + Mermaid** as manifest-tracked devDependencies
  (previously frozen / hardcoded CDN): `copy_katex()` + `copy_mermaid()` in
  the frontend build; Mermaid loads from the local asset with a CDN fallback.
- **pygments.css generated at build time** from the installed Pygments
  (was a frozen snapshot).
- **Studio CI coverage**: `ci.yml` gained a `studio` job (npm ci + compile +
  lint + test) and absorbed `frontend.yml` as a `frontend` job.

### Changed

- **Social plugin is opt-in**: removed from the always-loaded core plugins
  (it needs pillow + cairosvg); enable via `plugins: [social]`. Docs and
  demo configs updated accordingly.
- **Link/anchor validation fixes**: anchor problems are now persisted to
  `validation.json` (they were logged but never stored — the Studio
  diagnostics had nothing to show); fixed a shared class-level
  `link_warnings` list that duplicated warnings across every page.
- **Renamed directories**: `vscode-docsforge/` → `studio/`,
  `docsforge-docs/` → `docs/`, `examples/site/` → `examples/sites/`
  (gitignore negation removed — the global `site/` rule covers it now).
- **TypeScript 6.0.3** in Studio (TS 7 is outside the typescript-eslint
  peer range).
- **Demo deploy**: wrangler-action v4 (no pinned wrangler version).

### Fixed

- **Social card font fetch could hang builds**: Google Fonts requests had no
  timeout (reverted, upstream-style). The default cache moved to
  `.docsforge/cache/social`.
- **Demo pipeline**: fixed the unprivileged `rm -rf /var/lib/apt/lists/*`
  that failed every run; `neural-network.tex` needed `amssymb`; added the
  missing `shannon-state-machine.tex`.

## [12.4.0] — 2026-08-09

### Added

- **Social cards plugin** (`social`): vendored port of mkdocs-material's
  social plugin, flattened into `docsforge/core/social.py` (OpenGraph card
  generation with two-stage parallel rendering, cache + manifest, font
  download). Each i18n locale page gets its own card. Needs
  `pip install "docsforge[social]"` (pillow + cairosvg).
- **Lucide icon set**: 2022 icons, usable as `:lucide-name:` inline or in
  theme icon configs; stroke-based rendering support for `.md-icon`.
- **Link/anchor validation on every build**: link and anchor problems are now
  reported on every build, not only the first — validation data is persisted
  per page in the build cache and re-checked for pages that are not re-rendered.
- **Programmatic palette API**: `window.docsforge.setPalette({scheme, primary,
  accent})` applies and persists themes from inline scripts/embeds (e.g. the
  theme playground), including combinations with no header toggle.
- Examples: the demo site now lives in-repo (`examples/site/docsforge-demo`),
  with a `custom_dir` override, a custom-filter plugin example, a hooks
  example, and a CI build test; the demo deploys to Cloudflare Pages via
  GitHub Actions (with TeX Live for TikZ).

### Changed

- **Repository hygiene**: all vendored mkdocs-material MIT headers removed
  (attribution consolidated in the license page); parity tooling removed;
  frontend reproducibility enforced in CI and at release time.
- The service worker revalidates the manifest on every real page load
  (Navigation Timing API) — a redeployed site is picked up without a hard
  refresh; the 5-minute update poll and the hard-refresh monitor were removed.
- Sidebar height uses `dvh` so the left (nav) and right (TOC) sidebars
  scroll identically on iOS/iPadOS.

## [12.3.0] — 2026-08-06

### Changed

- **Repository flattened.** The monorepo `packages/` level is gone: the core
  package, `pyproject.toml`, `src/`, `tests/`, and the frontend pipeline live
  at the repo root; the docs site is `docsforge-docs/` and the VS Code
  extension is `vscode-docsforge/`. All workflows, Dockerfile, dependabot
  config, and docs links updated; the full package README is now the root
  README.
- **svgo 4.** The icon pipeline now uses svgo 4 (config migrated; `viewBox`
  preservation unchanged). Verified byte-reproducible build output.
- **pnpm 11** for the frontend build (the workspace file uses pnpm 10+ syntax
  that pnpm 9 rejected), with the `minimumReleaseAge` supply-chain gate
  disabled so dependabot bumps to freshly published versions pass CI.
- **Frontend CI is reproducible again**: `frontend.yml` fails if the build
  output differs from the committed `docsforge/templates/`, and the release
  workflow rebuilds the frontend from `src/` before publishing the wheel.
- The transition-time parity harness and baseline snapshot were removed
  (their job is done); `build_frontend.py` moved to the repo root.
- CI runs the full test suite, including a dedicated Playwright e2e job.

## [12.2.0] — 2026-08-06

### Added

- **Frontend built from source.** The Material theme is vendored as source
  under `src/` (mkdocs-material v9.7.7) and built by an
  in-repo pipeline (`scripts/build_frontend.py`): esbuild bundles, sass +
  autoprefixer CSS, svgo icons, minified templates and service worker. Every
  shipped asset is reproducible, and parity gates
  (`scripts/check_frontend_parity.py`) verify it per area on CI.
- **DocsForge frontend customizations now live in source** instead of
  hand-patches to minified bundles: service worker (manifest-driven delta
  sync, locale-aware page serving, offline fast-404, manifest-aware candidate
  skipping), stateless i18n language switcher (IndexedDB-backed), per-locale
  search index, per-locale 404 pages, and the `X-DocsForge-Instant-Nav`
  header that keeps instant navigation on the preferred locale.

### Changed

- Service worker ships minified with `__DOCSFORGE_BASE_URL__` /
  `__DOCSFORGE_BUILD_HASH__` placeholders; `docsforge build` injects the real
  base path and a deterministic hash so SW bytes change between builds.
- The SW skips page candidates absent from `cache-manifest.json` — a stored
  preference for the (unsuffixed) default locale no longer requests
  `index.en.html` (404s).
- Blog posts without a `title:` front-matter key no longer crash the build
  when the meta plugin is active.
- `scripts/check_frontend_parity.py` gains `--vs-ref` (output diff vs a git
  ref, no build) and sentinel-marker checks.

## [12.0.0] — Unreleased

### Changed

- **BREAKING: Locale-agnostic i18n architecture.** Translated pages are now emitted as siblings (`index.html` and `index.<locale>.html` in the same directory) and share the same public URL. The service worker stores the user's preferred locale in IndexedDB and serves the matching sibling on every request. This removes `/<locale>/` sub-sites, fallback pages, per-locale asset copies, and link/asset rewriting.
- **i18n search is locale-aware.** Each locale has its own `search/search_index.<locale>.json`; the frontend loads the index for the currently displayed language instead of always searching the default locale.
- **i18n language switcher reloads the same URL.** Selecting a language writes the preference to IndexedDB and reloads the current page, so the switcher never produces stale locale-specific URLs.

### Removed

- **i18n `fallback_to_default` option.** It is now ignored because fallback pages are no longer generated.

## [11.5.4] — 2026-07-07

### Fixed

- **i18n link rewriting now handles unquoted and single-quoted `href` attributes.** The HTML minifier emits attributes like `href=second/`, which the link rewriter previously missed, causing locale pages to link back to the default-language site. It now rewrites double-quoted, single-quoted, and unquoted `href` values.
- **i18n `nav_translations` now apply to Page nav items.** Previously only Section titles were translated; Page nav items now use `nav_translations` too, with frontmatter titles used as the fallback when no explicit nav title or translation is configured.

## [11.5.3] — 2026-07-07

### Fixed

- **i18n fallback pages now inherit titles and nav overrides.** Fallback locale pages (and translated pages created before navigation runs) no longer render nav items as "None"; they use the default page title and any custom `nav` title configured for that entry.
- **Locale links now rewrite for all pages, not just nav pages.** Internal links from a translated page to a fallback/non-nav page now correctly stay inside the locale subtree instead of climbing out to the default-language URL.

## [11.5.2] — 2026-07-07

### Added

- **i18n asset fallback.** Translated assets (e.g. `assets/diagram.zh.png`) are emitted under the locale path (`zh/assets/diagram.png`). If a translation is missing, the default asset is copied there automatically, so locale sites never lose images, CSS, or other docs assets.
- **Per-locale Material UI language.** Translated pages now load the matching Material UI string file, so `<html lang>`, search placeholders, and the language-switcher label follow the page locale instead of staying in the default language.

### Fixed

- **False-positive nav warnings for translated pages.** `docsforge build` and `docsforge serve` no longer log "pages exist in the docs directory, but are not included in the nav" for translated `.zh.md` files handled by the i18n plugin.
- `docsforge check` now treats `material/i18n` as a built-in plugin instead of a third-party plugin.

## [11.5.1] — 2026-07-06

### Fixed

- **i18n language switcher used server-absolute URLs.** The alternate URLs included the `site_url` subpath, so when the template `url` filter resolved them relative to the current page on sites deployed under a path (e.g. `https://qqshi13.github.io/docsforge/`), the links pointed to `docsforge/docsforge/...`. The i18n plugin now emits page-relative URLs (`page.url`) so the switcher and `<link rel="alternate">` tags stay inside the docs root.

## [11.5.0] — 2026-07-06

### Added

- **Built-in i18n plugin (`material/i18n`).** Add translated files next to your default-language files (e.g. `index.zh.md` beside `index.md`) and DocsForge builds a default site at the root plus one sub-site per locale under `/<locale>/`. Supports fallback pages, per-language navigation/title translations, a header language switcher, `<link rel="alternate" hreflang="...">` tags, per-locale search indexes, and per-locale sitemaps.
- New documentation page: [Multi-language sites](../setup/i18n.md).

### Fixed

- Material theme now ships a default `palette` so builds no longer fail when `theme.palette` is omitted.
- Removed `properdocs_version`/`mkdocs_version` legacy fields from the template context.
- VS Code extension build restored by rolling TypeScript back to `^5.9.3` and `@types/node` to `^22.20.0` with `commonjs`/`node` module resolution.

## [11.3.12] — 2026-06-27

### Added

- **Browser E2E tests (Playwright).** A 5-test Chromium suite (`tests/e2e/`) covering the service-worker behavior that can't be unit-tested: SW installs and caches the visible page, offline reload serves the cached page, `search_index.json` is served, and hover-prefetch caches the destination so it loads offline. The tests skip gracefully when no browser is available (so the default `pytest` run is unaffected); a dedicated non-blocking `e2e` CI job on `ubuntu-latest` installs Chromium and runs `pytest -m e2e`.

## [11.3.11] — 2026-06-27

### Added

- **VS Code extension tests (10).** Added a mocha + ts-node suite for the extension's pure helpers: config-file discovery (`findConfig`/`hasConfig`, `.yml` preferred over `.yaml`) and server-URL extraction from stdout. Extracted the helpers into a vscode-free `src/pure.ts` (behavior-preserving) so they're testable without launching VS Code. CI now runs `npm test` in the `build-vsix` job; `test/` is excluded from the VSIX.

## [11.3.10] — 2026-06-27

### Added

- **Serve / live-reload unit tests (15).** Covers `_find_available_port` (free, in-use increment, all-in-use, firewall-dropped-SYN with the short-timeout WSL fix), `_serve_url`/`_normalize_mount_path`/`_try_relativize_path`, and the rebuild-queueing logic that guards against the infinite reload loop (events during a build are queued via `_pending_rebuild`, not signaled).

### Changed

- Extracted the live-reload file-watch callback to a testable `LiveReloadServer._on_file_event` method (behavior-preserving).

## [11.3.9] — 2026-06-26

### Added

- **Reproducible builds via `SOURCE_DATE_EPOCH`.** `get_build_datetime()` now honors the standard `SOURCE_DATE_EPOCH` environment variable (reproducible-builds.org). When set, the build date, page `update_date`, sitemap `<lastmod>`, and `sitemap.xml.gz` mtime are all derived from that timestamp instead of the wall clock — so two builds of the same source produce byte-identical output (verified: identical content hash across clean builds). Defaults to the current time when unset.

### Changed

- **Search index entries are now sorted by location** before serialization, guaranteeing byte-reproducible `search_index.json` even if the build loop populates entries in non-deterministic order.

## [11.3.8] — 2026-06-26

### Fixed

- **Template edits now trigger a full rebuild.** The build cache only tracked source-`.md` hashes, the config hash, and the package version — so editing `base.html`, a partial, or a `theme.custom_dir` template did not rebuild unchanged pages (stale output). The build now records a stat-only signature of all `.html`/`.xml` templates in the theme dirs (the 14k+ `.icons/` excluded) and forces a full rebuild when it changes. Editing `base.html` etc. now rebuilds every page.

## [11.3.7] — 2026-06-26

### Changed

- **Parallel Markdown rendering.** `_populate_page` (read source + `markdown.convert`, the CPU-heavy part of the build) now runs across a `ThreadPoolExecutor` (up to 32 workers). The per-thread `Markdown` instance makes `render()` thread-safe, so only the plugin event calls and `config._current_page` are serialized via a lock. Template rendering (`_build_page`) stays serial to avoid the sidebar-active race. Cold build of the docs site: ~10s → ~7s; output is byte-identical across builds (verified over 5 runs).

## [11.3.6] — 2026-06-26

### Fixed

- **DocsForge upgrades now trigger a full rebuild.** The build cache only tracked source-`.md` hashes and the `docsforge.yml` hash, so upgrading DocsForge (new theme templates / service worker / build logic) did not rebuild unchanged pages — the new SW and templates wouldn't reach the built site until a source file was edited. The cache now records the package version and forces a full rebuild when it changes.
- **Config changes now actually rebuild unchanged pages.** `cache.invalidate()` deleted disk files but left the planner's in-memory hashes intact, so a config/package change didn't rebuild pages whose source was unchanged (off-by-one: the change applied on the *next* build, not the current one). `planner.invalidate()` clears both in-memory and disk state. The `meta` (mtime/size hash cache) is retained across a version bump so the rebuild still skips re-reading unchanged sources.

## [11.3.5] — 2026-06-26

### Added

- **Hover/focus link prefetch.** Internal links are now prefetched on `mouseover`/`focusin` (fire-and-forget through the service worker's `serveCurrentPage`), so the destination page is already cached when the user clicks — page switches become instant. Same-origin only, deduped, skips same-page/anchor links.

### Fixed

- **SW update message aligned with the client.** The SW now posts `DOCSFORGE_UPDATE_READY` (the message name `base.html` already listens for) instead of the unused `docsforge-updated`.

## [11.3.4] — 2026-06-26

### Changed

- **Build: mtime+size pre-filter for file hashing.** `should_rebuild` and `cache-manifest.json` generation re-read and SHA-256'd every source `.md` on every build. They now consult a `{path: {mtime, size, hash}}` cache (`meta.json`) and reuse the cached hash when `stat()` reports the same mtime and size — a stat instead of a full read+hash. On a no-op build this makes the hashing phase stat-only (docs site: 0.87s → 0.66s; bigger gains on large sites).

## [11.3.3] — 2026-06-26

### Changed

- **Build: skip asset optimization when the site is unchanged.** `optimize_assets` re-scanned every HTML/CSS/JS on every build. It now runs only when a page was actually rebuilt or the source set changed; on a no-op incremental build it's skipped entirely (docs site: 1.61s → 0.87s).

## [11.3.2] — 2026-06-26

### Changed

- **Build: skip the orphan-output scan when no source files were deleted.** `find_orphaned_outputs` walked the entire `site_dir` on every build, but orphaned outputs can only appear when a source is *removed*. The build now records the source-URI set (`sources.json`) and skips the `site_dir` walk when the set is unchanged or only grew since the last build. On a cache hit (typical incremental build) this removes a full output-tree traversal.

## [11.3.1] — 2026-06-26

### Changed

- **SW: conditional manifest fetch.** `fetchManifest` now uses `fetch(cache-manifest.json, { cache: 'no-cache' })` instead of cache-busting with `?v=Date.now()`. The static host returns **304** when the manifest is unchanged, so rapid navigations no longer re-download the full manifest each time — same freshness, less bandwidth.

## [11.3.0] — 2026-06-26

### Changed

- **Service worker redesigned around "current page first".** The SW now treats `docsforge serve` and a deployed site identically and prioritizes the page you're actually viewing:
  - **Install is non-blocking** — just `skipWaiting()`, no more pre-cache-all that held the SW inactive until every page was fetched.
  - **`serveCurrentPage(request, manifest)`** runs on every navigation/page-switch: it fetches the manifest once, serves the current page from cache instantly if its hash is current, otherwise fetches+caches the fresh page and displays it (falling back to the stale cache offline). This is a *separate function* from the background sync.
  - **`syncCacheFromManifest(manifest)`** runs in the background (throttled ≥10 min, deduped) using the *same* fetched manifest, caching every other page that is missing or whose hash changed.
  - **`activate` primes the visible page first** (the tab the user is on), then background-syncs the rest — so "first install caches the current page first" is literally true.
  - Applies to **page switches too**: programmatic HTML fetches (Material instant navigation) are detected via `Accept: text/html` and routed through `serveCurrentPage`, not just hard navigations.

### Fixed

- **Manifest sync no longer re-hashes every cached HTML body.** `cache-manifest.json` stores source-`.md` hashes but the SW caches built HTML, so the old body-hash comparison never matched and every page was re-fetched on every sync. The SW now diffs the manifest against the previously-synced per-file hashes **plus checks cache existence** — a page is re-fetched only when missing or actually changed. No body hashing.

## [11.2.1] — 2026-06-26

### Changed

- **Service worker: far more efficient cache syncing.** Previously `syncCacheFromManifest` ran on *every* navigation — a network fetch of `cache-manifest.json` plus a re-hash (SHA-256 of the full body) of *every* cached page on each navigation after a deploy. Now:
  - **Throttled** to at most once per 10 minutes (and deduped so concurrent navigations share one sync).
  - **Diff-based** — the previous manifest's per-file hashes are stored, so sync only re-fetches pages whose hash actually changed. Cached bodies are no longer re-hashed on every sync (only a one-time hash check the first time a URL is seen).
  - On the docs site (44 pages) this removes ~44 SHA-256 ops + a manifest fetch per navigation, replaced by a single throttled fetch that touches only changed pages.
  - The SW now posts a `docsforge-updated` message to open tabs when content changes (forward-compatible hook; harmless if no client listener is wired).

## [11.2.0] — 2026-06-26

### Changed

- **`docsforge serve` now uses the exact same service-worker caching strategy as a deployed site — no localhost special-casing.** The previous versions special-cased `localhost`/`127.0.0.1` (first a hard network-only bypass, then a network-first variant) to keep livereload fresh. That made dev behave differently from production and broke offline dev. The SW now treats localhost identically to any other host: cache-first for HTML/assets, stale-while-revalidate for the rest, with background manifest-sync. Consequence: livereload auto-reloads may serve cached content until the SW's background sync catches up — the same freshness model as the deployed site. Dev is now faithful to production, including offline support after the server stops.

## [11.1.9] — 2026-06-26

### Added

- **Docker image now publishes version-numbered tags.** Previously only `latest` and `sha-*` were pushed (the `type=semver` metadata never fired because the build job checks out a commit SHA, not the tag). Each release now also publishes `ghcr.io/qqshi13/docsforge:<version>` (e.g. `:11.1.9`) and `:<major>.<minor>` (e.g. `:11.1`) for stable releases.
- **Friendly, helpful GitHub release notes.** Release bodies are now generated from the matching CHANGELOG entry, with install/upgrade commands, Docker pull/run examples, and a VS Code extension download hint — instead of a bare "Full Changelog" link.

### Fixed

- **`docsforge serve` pages now work offline after the server stops.** The service worker had a hard localhost bypass: on `localhost`/`127.0.0.1` it fetched from the network with **no caching and no fallback**, so once you stopped the dev server (or went offline) every page was blank. It now uses **network-first** for localhost — fresh content while the server runs (so livereload stays loop-free, the original reason for the bypass) — and caches successful responses so visited pages survive after the server is closed. The stale-cache reload loop stays fixed because the SW never serves stale HTML during a reload.

## [11.1.8] — 2026-06-25

### Fixed

- **Config-check summary now appears at the start of `build`/`serve` output, not the end.** `check()` prints to stdout via `print()`, while the build logs to stderr via `logging` (unbuffered). When the two streams are merged and piped — i.e. CI, `docker run`, or any `| grep`/`| tail` — stdout is block-buffered and doesn't flush until process exit, so the check block landed after the build logs even though it ran first. `check()` now flushes stdout before returning. (Regression guard added: `test_regression_config_check_appears_before_build_logs`.)

## [11.1.7] — 2026-06-24

### Added

- **`docsforge serve --strict`** — the dev server now accepts `--strict` (matching `docsforge build`). Rebuilds treat warnings as errors; the server stays alive and logs the abort so you can fix issues without restarting. The flag propagates `strict=True` through `DevServer.serve` → `serve_module.serve` → `load_config`.
- **Docker: customizable PDF browser.** Documented how to point PDF export at a different Chromium/Chrome via `PLAYWRIGHT_CHROMIUM_EXECUTABLE` (override the path, fall back to Playwright's bundled browser, or mount a host binary). See `docs/advanced/docker.md`.

### Changed

- The Docker guide now lists all `--strict` / PDF-browser / `--jobs` options with copy-pasteable `docker run` examples.

## [11.1.6] — 2026-06-24

### Added

- **75 more tests** (154 total): `test_files.py` (File model, dest_uri/url mapping, `get_files` walk), `test_config.py` (load_config, defaults, env-tag substitution, validation), `test_init.py` (project scaffolding), `test_search.py` (SearchIndex entries/tags/jieba gating), `test_tags.py` (Tag model), `test_privacy.py` (FragmentParser, mime map), `test_minify.py` (JS/CSS/HTML minification), `test_meta.py` (meta-file merge).

### Fixed

- **`load_config` crashed with `NameError` on invalid YAML.** The `except yaml.YAMLError` handler referenced an unimported `yaml`, so a syntax error in `docsforge.yml` produced a raw `NameError: name 'yaml' is not defined` instead of a friendly error. (Found by `test_config.py::test_invalid_yaml_raises`.)

## [11.1.5] — 2026-06-24

### Added

- **Test suite.** DocsForge now ships a pytest suite (79 tests) covering the incremental cache, config loading, the CLI front-end, utils, end-to-end builds, and a regression file with one named guard per historical bug. Previously the project had zero tests.

### Fixed

Bugs found while writing the test suite:

- **Incremental cache now works for non-root pages.** `BuildPlanner.find_orphaned_outputs` only checked `docs/<name>/index.md` for an output at `site/<name>/index.html`, missing the common `use_directory_urls=True` mapping `docs/<name>.md` → `site/<name>/index.html`. Every non-root page was therefore deleted as "orphaned" at the start of each build and rebuilt from scratch, defeating the incremental cache for them. Second build of the docs site dropped from ~4.7s to ~0.9s.
- **`detect_environment` always reported `docs_dir_exists: False`.** It referenced `_open_config_file` without importing it (the import lived in a different function's scope); the resulting `NameError` was swallowed by a bare `except`, so `docs_dir_exists`/`has_index` were never populated.
- **`_open_config_file` rejected `pathlib.Path` arguments.** It only handled `str`/`IO`/`None`; a `Path` fell through to the file-descriptor branch and crashed on `.seek(0)`. Now accepts any `os.PathLike`.
- **`BuildPlanner.save` did not update the in-memory `config_hash`.** After writing the config hash to disk, a subsequent `should_full_rebuild` on the same planner instance still saw the stale (None) value and forced a full rebuild.
- **Blog plugin `on_shutdown` could crash the build.** `rmtree(self.temp_dir)` raised `FileNotFoundError` when the temp dir was already gone (repeated builds in one process); cleanup is now idempotent.

## [11.1.4] — 2026-06-24

### Fixed

- **Incremental cache dependency tracking actually works now.** The v11.1.3 implementation had two defects that made it a silent no-op:
  - `build.py` passed `page.content` (rendered HTML) to `DependencyTracker.get_file_deps`, but the `pymdownx.snippets` `--8<--` include markers are consumed during `md.convert()`. It now passes `page.markdown` (the raw source, which retains the markers).
  - Include paths were resolved only relative to the source file's directory, but `pymdownx.snippets` resolves relative to its configured `base_path` (docsforge doesn't set one, so the default is the current working directory / project root). Includes are now resolved against `docs_dir`, the source file's directory, and the cwd.
- **Failed builds are no longer cached.** In strict mode, `_build_page` re-raises, but the build loop still called `planner.update_cache` afterward — marking a broken page as up-to-date so the next run silently skipped it. The cache is now only updated for pages that built successfully.

## [11.1.3] — 2026-06-23

### Fixed

- **Incremental cache now tracks snippet includes.** `DependencyTracker.get_file_deps` was a stub returning `[]`, so editing a file included via `pymdownx.snippets` (`--8<-- "path"`) did not trigger a rebuild. Includes are now resolved relative to the source file and watched for changes. A latent bug in `BuildPlanner.update_cache` that never stored dependency hashes (making the dep check a no-op) was also fixed.
- **Removed dead `_OPTIONAL_PLUGINS` code path** in `cli_core._check_optional_deps` — the empty plugin→dependency map and its unused `plugin_names` loop. The real `jieba`/`docsforge[chinese]` check is retained.

### Changed

- **Repo hygiene — untracked build artifacts removed from git:**
  - Removed 42 committed PDF build outputs under `docsforge-docs/pdf/`; the directory is now gitignored.
  - `docs/blog/index.md` (auto-generated by the blog plugin) untracked and properly gitignored at the package level. The previous root-level `docs/blog/index.md` pattern was slash-anchored and never matched the real path under `docsforge-docs/`.
  - Deleted stale `docsforge-vscode-11.0.0-beta.2.vsix` from disk.

## [11.0.0b1] — 2026-06-19

### Added

- **VSCode Extension: Open Preview** — Sidebar button opens the dev server in VS Code's Simple Browser via `simpleBrowser.api.open`.
- **VSCode Extension: Open Docs** — Sidebar button opens the DocsForge documentation site.
- **VSCode Extension: Stop Build** — Sidebar button to cancel a running build.
- **VSCode Extension: Managed external server** — Detects `docsforge serve` started in a terminal via `.docsforge/server.json` pidfile.
- **Pidfile** — `docsforge serve` writes `.docsforge/server.json` with PID and URL for external tools.
- **Content-based cache busting** — Downloaded external assets include a content hash in the filename.
- **Docs badge** — Compact and standard DocsForge badges.

### Changed

- **Service worker: bypass cache for localhost** — SW detects `localhost`/`127.0.0.1` and fetches from network. Prevents stale-cache reload loop during dev.
- **Livereload: `_rebuilding` flag** — File changes during a build are queued, not acted on immediately. One final rebuild fires afterward.
- **Tags template layout flattened** — `fragments/tags/{layout}/tag.html` → `fragments/tags/{layout}-tag.html`, `listing.html` → `{layout}-listing.html`.

### Fixed

- **Asset optimizer: unquoted HTML attributes** — Made regex quotes optional to match Material's unquoted output.
- **Privacy plugin: `url_relative_to` argument order** — Path was from file to page instead of page to file.
- **Privacy plugin: path normalization** — Regex `/.` matched `.icons` → `_icons`. Fixed.
- **Webserver: `.well-known` route** — Chrome DevTools probes returned 404.
- **Infinite reload loop** — `_rebuilding` flag + SW localhost bypass.

### VSCode Extension

- Open Preview via `simpleBrowser.api.open`
- Open Docs sidebar button
- Progress notification dismisses on stop
- Pidfile detection with 3s polling
- Stop external server (kill by PID)
- Stop Build button
- Sidebar state sync for server and build status

## [10.9.9] — 2026-06-18

### Fixed

- **Favicon 404** — Asset optimizer regex made quotes optional.
- **Privacy font CSS path** — `url_relative_to()` argument order fixed.
- **Privacy path normalization** — `/.` regex too broad.

### Added

- **Pidfile** — `.docsforge-server.json` for external server detection.
- **VSCode Extension: Open Preview, Open Docs**.

## [10.9.8] — 2026-06-18

### Added

- **Unified release workflow** — `release.yml` with version bump, commit, tag, release, PyPI, VSIX.
- **DocsForge badges** — Compact (110×20) and standard SVG badges.
- **Docs: Render, DigitalOcean deployment guides**.

### Changed

- **Tags template layout flattened** — Subdirectory → prefix naming.

## [10.9.7] — 2026-06-18

### Added

- **Unified release workflow** — Replaces `publish.yml` + `bundle-extension.yml`.
- **VSCode Extension: sidebar improvements** — 10+ bug fixes.

## [10.9.6] — 2026-06-18

### Fixed

- **Privacy: nested URLs in downloaded CSS**.
- **Font-display swap for Google Fonts**.

### Added

- **Hash-based cache manifest** for offline sync.
- **`.well-known/` browser probes** — 200 + empty JSON.

## [10.9.5] — 2026-06-17

### Changed

- **Simplify build** — Always complete output.

### Fixed

- **WSL port detection** — Socket timeout.
- **SW only re-caches on content change**.

## [10.9.4] — 2026-06-17

### Fixed

- **Python `__version__` sync with release.**

## [10.9.3] — 2026-06-17

### Fixed

- **Hot-reload duplicate builds** — Race condition.

## [10.9.2] — 2026-06-17

### Fixed

- **Export plugin directory handling.**

## [10.9.1] — 2026-06-11

### Fixed

## [10.9.0] — 2026-06-11

### Added

- **Git revision dates** — Every page now automatically shows "Last updated" and "Created" dates from git history. No configuration required — works out of the box for any docs site in a git repository. The dates are read from `git log` and formatted as human-readable strings (e.g., "Jun 11, 2026"). The existing `source-file.html` template already supported this — now it's actually populated. Disable with `extra.git_revision_date: false` in docsforge.yml.

- **CLI serve options** — Added `--no-open`, `--port`, and `--host` flags to `docsforge serve`:
  ```bash
  docsforge serve --no-open          # Don't auto-open browser
  docsforge serve --port 3000        # Serve on port 3000
  docsforge serve --host 0.0.0.0     # Serve on all interfaces
  ```

### Changed

- **All theme features enabled by default** — The material theme now enables a rich set of features out of the box, so new sites get the full experience without needing a long `features:` list in docsforge.yml. New defaults include:
  - `content.action.edit`, `content.action.view`
  - `content.code.annotate`, `content.code.copy`
  - `content.tooltips`
  - `navigation.footer`, `navigation.indexes`, `navigation.sections`, `navigation.tabs`, `navigation.top`, `navigation.tracking`, `navigation.instant`, `navigation.instant.progress`
  - `search.highlight`, `search.share`, `search.suggest`
  - `toc.follow`

## [10.8.12] — 2026-06-11

### Optimized

- **Markdown instance reuse** — Added per-thread caching of `markdown.Markdown` instances in `pages.py`. Previously, every page created a new Markdown instance, re-initializing all extensions (pymdownx, codehilite, etc.) from scratch. With 36 pages and 10+ extensions, this was a significant overhead. Now:
  - Each thread gets a cached Markdown instance keyed by `(extensions, configs)`
  - Instances are `reset()` between pages instead of recreated
  - **Build time improvement**: ~2.5s (was ~3.4s) — **~25% faster**
  - Especially impactful for large sites with many Markdown extensions

- **Streamlined build.py** — Multiple internal optimizations:
  - Removed redundant `if _page_lock: with _page_lock:` branching in `_populate_page` (it was always called sequentially, no lock needed)
  - Removed nested `_do_build()` closure in `_build_page` that added function call overhead per page
  - Cached `files.documentation_pages()` result instead of calling it 3 times per build
  - Moved `hashlib` import from inline (inside `_inject_sw_build_hash`) to module top level
  - Simplified lock handling: always acquire lock in `_build_page`, removed `None` fallback path

- **Removed "Cyrus" from copyright headers** — Found and fixed 3 remaining files that still had "Cyrus" in the copyright string: `theme.py`, `preview.py`, `filter_config.py`

## [10.8.11] — 2026-06-08

### Changed

- **Lazy background caching** — Replaced the blocking `cache.addAll()` during service worker install with non-blocking incremental background caching. Previously, the SW tried to download all pages at once during install, which could block the initial page load. Now:
  1. The SW installs and activates immediately — the current page loads without delay.
  2. After activation, other pages are cached one by one in the background via `backgroundCachePages()`.
  3. The current page is already cached by the `fetch` handler when visited.
  4. A `DOCSFORGE_CACHE_COMPLETE` message is sent to all clients when done, so the UI can show a subtle indicator (e.g., "All pages available offline").

## [10.8.10] — 2026-06-08

### Fixed

- **Service worker pre-cache URL resolution** — `PRE_CACHE_PAGES` URLs were relative to the site root (e.g., `"./"`, `"advanced/customization/"`), but `cache.addAll()` inside the SW resolves URLs relative to the **SW script location** (`/assets/javascripts/sw.js`). This caused all pre-cache requests to fail silently, leaving the cache empty and breaking offline support. All pre-cache URLs now prefixed with `../../` so they correctly resolve from the SW to the site root.
- **Offline 404 fallback for subpath deployments** — `cache.match("/404.html")` was hardcoded to the domain root, which is wrong for sites deployed under a subpath (e.g., `/docsforge/`). The SW now computes `BASE_URL` from its own location and uses `BASE_URL + '404.html'` for the fallback.

### Added

- **PWA update notification** — When a new DocsForge version is deployed, the service worker activates and sends a `DOCSFORGE_UPDATE_READY` message to all open tabs. The page displays a fixed banner at the top: *"A new version of this documentation is available."* with **Refresh** and **Dismiss** buttons. Users can click Refresh to immediately load the new content, or Dismiss to keep reading the current version.
- **Periodic update checks** — The page checks for service worker updates every 5 minutes (`registration.update()`), so users get notified of new content even on long-running sessions without needing to reload manually.

## [10.8.9] — 2026-06-07

### Added

- **Full PWA / offline support** — DocsForge now generates a `manifest.json` and pre-caches all HTML pages during the service worker install phase, enabling full offline browsing of all documentation pages after the first visit.
  - **`manifest.json`** — Generated automatically with site name, description, theme color (extracted from palette), and start URL. Linked via `<link rel="manifest">` in the `<head>` of every page.
  - **Pre-caching all pages** — The service worker now receives a `__PRE_CACHE_PAGES__` placeholder that is replaced at build time with the complete list of all built HTML page URLs. During `install`, the SW caches every page so they work offline immediately without needing to visit each page first.
  - **Cache-first strategy** — The service worker now uses `cacheFirstWithNetworkFallback` for HTML documents (was `staleWhileRevalidate` which caused network requests on every navigation). This means pages load instantly from cache even online, with a background update.
  - **Offline fallback** — If a page is not cached and the user is offline, the SW serves the 404 page (or a generic offline message if 404 isn't cached).

### Changed

- **Service worker strategy** — Switched from `staleWhileRevalidate` to `cacheFirstWithNetworkFallback` for HTML pages and assets. This prioritizes offline reliability and instant loads over always-fresh content. For most documentation sites, this is the desired behavior.

### Fixed

- **Removed "Cyrus" from all docs** — Eliminated all remaining references to "Cyrus" from documentation, site footer, and copyright strings. The `license.md` and `docsforge.yml` site author/copyright now use "QQ" only.

## [10.8.8] — 2026-06-06

### Changed

- **Always dirty builds** — Removed the `build_type` parameter from `serve()` and all `dirty=False` defaults. All builds are now incremental by default. The `dirty` flag was a legacy concept that caused confusion — full rebuilds are only triggered when the config file changes (detected by hash), and `clean_directory` + `cache.invalidate()` are skipped unless the config changes.

## [10.8.7] — 2026-06-06

### Fixed

- **`docsforge serve` cache invalidation** — `DevServer.serve()` was not passing `build_type='dirty'` to `serve_module.serve()`, causing the dev server to do full rebuilds with cache invalidation on every file change. This made live reload painfully slow. The `build` command already did dirty/incremental builds by default; now `serve` does too.

## [10.8.6] — 2026-06-06

### Fixed

- **Asset 404s on sub-pages** — `base_url` computed by `get_relative_url()` returned `..` without trailing slash for pages at subdirectories. Without the trailing slash, `_get_relative_url` treated it as a filename (stripped it), causing CSS/JS/asset paths to resolve relative to the page directory instead of the site root. Added trailing slash normalization to `get_context()` and `_build_template()`.

## [10.8.5] — 2026-06-06

### Fixed

- **Sidebar race condition** — ThreadPoolExecutor parallel page builds caused multiple pages to be marked `active` simultaneously. Each `Page.active` setter propagates to its parent `Section`, so concurrent builds leaked active state between pages. This resulted in the sidebar showing multiple sections as expanded when only the current section should be. Restructured `_build_page` to hold the existing `RLock` for the entire template render + file write phase, ensuring only one page is ever active at a time.

## [10.8.4] — 2026-06-06

### Fixed

- **Search index 404 on non-root pages** — `base_url` in `build.py` was computed backwards: `get_relative_url('.', page.url)` returned the path *from* root *to* page instead of *from* page *to* root. The JS injected this into page config as `base`, then resolved `search/search_index.json` against it, producing a duplicated path like `/docsforge/getting-started/getting-started/search/search_index.json`. Fixed to `get_relative_url(page.url, '.')`.
- **Sidebar overlapping footer on desktop** — Added `max-height: calc(100vh - 2.4rem)` to `.md-sidebar__scrollwrap` at `min-width: 60em` to prevent the sidebar from extending past the viewport and overlapping the footer.

## [10.3.3] — 2026-05-17

### Added

- **Versioned service worker** — Each build generates a unique hash in the SW, ensuring browsers install the new version and purge old caches
- **Auto cache cleanup** — Old caches automatically deleted when new SW activates
- **Offline support** — All same-origin files cached; HTML uses network-first, assets use cache-first
- **PWA-ready** — Service worker registration in every built page

### Fixed

- Service worker scope set to `/` (root) instead of `/assets/javascripts/` so it can intercept all requests

## [10.3.2] — 2026-05-17

### Fixed

- Service worker scope fixed to `/` so it can cache blog posts and documentation pages
- Added `request.mode === "navigate"` check for better HTML page detection

## [10.3.1] — 2026-05-17

### Fixed

- `.icons/` directory now included in PyPI wheel build
- Added `artifacts` pattern in `pyproject.toml` to ensure Material theme icons are packaged

## [10.3.0] — 2026-05-17

### Added

- **TikZ diagram support** — Write TikZ diagrams in Markdown, automatically compiled to SVG at build time
- **Theme playground** — Interactive palette switcher with live preview
- **Blog plugin** — Built-in blogging with authors, tags, archive, pagination, and RSS feeds

### Fixed

- Source repo blank spot fixed (removed fixed 234px width when no stars/forks)
- Theme persistence across page navigation (uses `__md_scope` instead of per-page URLs)
- Palette toggle button highlight sync
- 404 page styling

### Changed

- Cleaned up unrelated development files from repo
- All repos use `main` as default branch

## [10.2.0] — 2026-05-16

### Added

- **Vendored ProperDocs + Material** — Self-contained, no external dependencies
- **GitHub Pages deployment** — GitHub Actions workflow for auto-deployment
- **PyPI publishing** — Automated releases via GitHub Actions

## [10.1.0] — 2026-05-10

### Added

- **Zero-config Markdown** — 31 extensions loaded by default (all pymdownx + python-markdown). No `markdown_extensions:` config needed.
- **KaTeX math** — Vendored KaTeX (1.5MB) renders `$$...$$` inline and display math. No CDN calls for readers, no config.
- **Pygments highlighting** — Syntax-colored code blocks at build time. No client-side JS.
- **Dark mode toggle** — Light/dark mode switch in header. Auto-detects system preference.
- **Auto-loaded plugins** — search, tags, blog, info, meta, minify, privacy all work without config.
- **Self-hosted fonts** — Privacy plugin downloads and caches Google Fonts locally.

### Changed

- **Config file** renamed from `properdocs.yml` to `docsforge.yml`
- **Theme namespace** changed from `mkdocs.themes` to `docsforge.themes`
- **Plugin system** — 6 plugins removed, 7 remain as built-in defaults

### Removed

- `typeset` — Users can write Unicode directly
- `optimize` — Requires external `pngquant` binary
- `social` — Requires Pillow + CairoSVG
- `projects` — Niche multi-project feature
- `offline` — Privacy plugin covers most use cases
- `group` — Plugin orchestrator (niche)

## [0.1.0] — 2025-05-10

### Added

- Initial release

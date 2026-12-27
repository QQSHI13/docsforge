/**
 * Editor intelligence providers for DocsForge markdown — no LSP, everything
 * computed from the docs tree and the build's validation.json.
 *
 * Registered only for markdown documents inside the workspace docs_dir.
 */
import * as vscode from 'vscode';
import * as fs from 'fs';
import * as path from 'path';
import {
  extractHeadings,
  extractLinks,
  splitAnchor,
  resolveLinkTarget,
  docsDirFromConfig,
  formatMarkdown,
  slugRulesFor,
  findHeadingForAnchor,
  walkDocs,
  srcUriOfPath,
  linkTargetPrefix,
  filterDocsByPrefix,
  toRelativeDisplay,
  linkAtPosition,
  linkDestEditRange,
  relativeLinkTarget,
  isExternalLinkTarget,
  matchAnchors,
  snippetDocCandidates,
  inFencedCode,
  snippetPathPrefix,
  anchorPrefix,
  frontmatterRange,
  FRONTMATTER_KEYS,
  HIDE_VALUES,
  SEARCH_CHILD_KEYS,
} from './links';
import { getHeadings } from './studioCache';
import { installedIconsDir } from './environment';

/** Re-exported pure helpers (canonical implementations live in links.ts). */
export { linkTargetPrefix, filterDocsByPrefix, toRelativeDisplay };

/** Docs-relative URI for a file, or null when outside the docs dir.
 *  Central guard for non-docs .md files (e.g. root README.md) that match the
 *  broad `root/**​/*.md` selector but would otherwise produce garbage via
 *  `fsPath.slice(docsDir.length + 1)`. */
export function srcUriOf(
  root: string, docsDirAbs: string, fsPath: string,
): string | null {
  void root;
  return srcUriOfPath(docsDirAbs, fsPath);
}

/** Cached docs file list per workspace root (avoids readdirSync walks on
 *  hot paths like completion keystrokes and lightbulb requests). */
export class DocsFileCache {
  private files: Array<{ absPath: string; srcUri: string }> | null = null;
  private nameIndex: Map<string, string[]> | null = null;
  private watcher: vscode.FileSystemWatcher | null = null;
  private debounce: NodeJS.Timeout | null = null;

  constructor(
    private root: string,
    private docsDirAbs: string,
  ) {}

  getFiles(): Array<{ absPath: string; srcUri: string }> {
    if (!this.files) {
      try {
        this.files = fs.existsSync(this.docsDirAbs) ? walkDocs(this.docsDirAbs) : [];
      } catch {
        this.files = [];
      }
    }
    return this.files;
  }

  /** Basename → srcUris index (single walk per request, not per link). */
  findByName(wanted: string): string[] {
    if (!this.nameIndex) {
      this.nameIndex = new Map<string, string[]>();
      for (const f of this.getFiles()) {
        const base = f.srcUri.slice(f.srcUri.lastIndexOf('/') + 1);
        const list = this.nameIndex.get(base) ?? [];
        list.push(f.srcUri);
        this.nameIndex.set(base, list);
      }
    }
    return this.nameIndex.get(wanted) ?? [];
  }

  invalidate(): void {
    this.files = null;
    this.nameIndex = null;
  }

  scheduleInvalidate(delayMs = 250): void {
    if (this.debounce) {
      clearTimeout(this.debounce);
    }
    this.debounce = setTimeout(() => {
      this.debounce = null;
      this.invalidate();
    }, delayMs);
  }

  ensureWatcher(context: vscode.ExtensionContext): void {
    if (this.watcher) {
      return;
    }
    try {
      const docsDir = path.relative(this.root, this.docsDirAbs) || 'docs';
      const pattern = new vscode.RelativePattern(this.root, `${docsDir}/**/*.md`);
      this.watcher = vscode.workspace.createFileSystemWatcher(pattern);
      this.watcher.onDidCreate(() => this.scheduleInvalidate(), null, context.subscriptions);
      this.watcher.onDidDelete(() => this.scheduleInvalidate(), null, context.subscriptions);
      context.subscriptions.push(this.watcher);
    } catch {
      this.watcher = null;
    }
  }

  dispose(): void {
    if (this.debounce) {
      clearTimeout(this.debounce);
      this.debounce = null;
    }
    this.watcher?.dispose();
    this.watcher = null;
  }
}

const docsCaches = new Map<string, DocsFileCache>();

/** Shared cache for a workspace root (created lazily, watcher on register). */
export function getDocsCache(root: string): DocsFileCache {
  const existing = docsCaches.get(root);
  if (existing) {
    return existing;
  }
  const docsDirAbs = path.join(root, docsDirFromConfig(root));
  const cache = new DocsFileCache(root, docsDirAbs);
  docsCaches.set(root, cache);
  return cache;
}

/** Dispose all docs caches (tests / deactivate). */
export function disposeDocsCaches(): void {
  for (const cache of docsCaches.values()) {
    cache.dispose();
  }
  docsCaches.clear();
}

/** Whether a document is a markdown doc inside the project's docs dir. */
export function isDocDocument(
  document: vscode.TextDocument, root: string,
): boolean {
  if (document.languageId !== 'markdown') {
    return false;
  }
  const docsDir = path.join(root, docsDirFromConfig(root));
  const fsPath = document.uri.fsPath;
  return fsPath.startsWith(docsDir + path.sep) || fsPath === docsDir;
}

/** Read a doc's text, or null. */
function readDoc(absPath: string): string | null {
  try {
    return fs.readFileSync(absPath, 'utf-8');
  } catch {
    return null;
  }
}

/** Offset → Position using the document's line offsets. */
function offsetToPosition(text: string, offset: number): vscode.Position {
  const before = text.slice(0, offset);
  const line = before.split('\n').length - 1;
  const lastNl = before.lastIndexOf('\n');
  const ch = lastNl === -1 ? offset : offset - lastNl - 1;
  return new vscode.Position(line, ch);
}

/* ------------------------------------------------------------------ */

class DocsForgeDocumentSymbolProvider implements vscode.DocumentSymbolProvider {
  provideDocumentSymbols(document: vscode.TextDocument): vscode.DocumentSymbol[] {
    const text = document.getText();
    const lines = text.split('\n');
    const headings = extractHeadings(text);
    if (!headings.length) {
      return [];
    }
    const symbols: vscode.DocumentSymbol[] = [];
    // Stack of open symbols with their heading level.
    const stack: Array<{ level: number; symbol: vscode.DocumentSymbol }> = [];
    for (const h of headings) {
      const lineLen = lines[h.line]?.length ?? 0;
      const range = new vscode.Range(h.line, 0, h.line, lineLen);
      const sym = new vscode.DocumentSymbol(
        h.title, `H${h.level}`, vscode.SymbolKind.String, range, range,
      );
      // Pop parents that are deeper or equal in level.
      while (stack.length && stack[stack.length - 1].level >= h.level) {
        stack.pop();
      }
      if (stack.length) {
        stack[stack.length - 1].symbol.children.push(sym);
      } else {
        symbols.push(sym);
      }
      stack.push({ level: h.level, symbol: sym });
    }
    return symbols;
  }
}

class DocsForgeFoldingProvider implements vscode.FoldingRangeProvider {
  provideFoldingRanges(document: vscode.TextDocument): vscode.FoldingRange[] {
    const text = document.getText();
    const lines = text.split('\n');
    const ranges: vscode.FoldingRange[] = [];
    const headings: number[] = [];
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(/^(#{1,6})\s/);
      if (m) {
        headings.push(i);
      }
    }
    for (let i = 0; i < headings.length; i++) {
      const end = i + 1 < headings.length ? headings[i + 1] - 1 : lines.length - 1;
      if (end > headings[i]) {
        ranges.push(new vscode.FoldingRange(headings[i], end));
      }
    }
    // Fenced code blocks
    let inFence = false;
    let fenceStart = 0;
    for (let i = 0; i < lines.length; i++) {
      if (/^```/.test(lines[i]) || /^~~~/.test(lines[i])) {
        if (!inFence) {
          inFence = true;
          fenceStart = i;
        } else {
          inFence = false;
          if (i > fenceStart + 1) {
            ranges.push(new vscode.FoldingRange(fenceStart, i));
          }
        }
      }
    }
    return ranges;
  }
}

class DocsForgeDefinitionProvider implements vscode.DefinitionProvider {
  constructor(private root: string) {}

  provideDefinition(document: vscode.TextDocument, position: vscode.Position): vscode.Location | null {
    const text = document.getText();
    const line = text.split('\n')[position.line];
    if (!line) {
      return null;
    }
    const link = linkAtPosition(line, extractLinks(line), position.character);
    if (!link) {
      return null;
    }
    const { target, anchor } = splitAnchor(link.dest);
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    if (!srcUri) {
      return null;
    }
    // Empty target = same-page anchor link.
    const resolved = target
      ? resolveLinkTarget(docsDirAbs, srcUri, target)
      : { absPath: document.uri.fsPath, srcUri };
    if (!resolved || !fs.existsSync(resolved.absPath)) {
      return null;
    }
    const targetText = readDoc(resolved.absPath);
    let pos = new vscode.Position(0, 0);
    if (anchor && targetText) {
      const headings = extractHeadings(targetText);
      // Honors toc.unique() duplicates: `#install_1` is the second `install`.
      const found = findHeadingForAnchor(headings, anchor, slugRulesFor(this.root) ?? undefined);
      if (found) {
        pos = new vscode.Position(found.line, 0);
      }
    }
    return new vscode.Location(vscode.Uri.file(resolved.absPath), pos);
  }
}

class DocsForgeHoverProvider implements vscode.HoverProvider {
  constructor(private root: string) {}

  provideHover(document: vscode.TextDocument, position: vscode.Position): vscode.Hover | null {
    const text = document.getText();
    const line = text.split('\n')[position.line];
    if (!line) {
      return null;
    }
    const link = linkAtPosition(line, extractLinks(line), position.character);
    if (!link) {
      return null;
    }
    const { target, anchor } = splitAnchor(link.dest);
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    if (!srcUri) {
      return null;
    }
    // External URLs are not local links: no broken-link hover for them.
    if (target && isExternalLinkTarget(target)) {
      return null;
    }
    // Empty target = same-page anchor link.
    const resolved = target
      ? resolveLinkTarget(docsDirAbs, srcUri, target)
      : { absPath: document.uri.fsPath, srcUri };
    if (!resolved) {
      return new vscode.Hover('*Broken link:* target escapes the docs directory.');
    }
    if (!fs.existsSync(resolved.absPath)) {
      return new vscode.Hover('*Broken link:* target file not found.');
    }
    const targetText = readDoc(resolved.absPath);
    if (anchor) {
      const headings = extractHeadings(targetText ?? '');
      // Accepts `#install` and its toc.unique() duplicates (`#install_1`).
      const found = findHeadingForAnchor(
        headings, anchor, slugRulesFor(this.root) ?? undefined,
      );
      if (!found) {
        return new vscode.Hover(`*Broken link:* no anchor \`#${anchor}\` in target.`);
      }
      return new vscode.Hover(`**${found.title}** — \`${resolved.srcUri}#${anchor}\``);
    }
    const preview = (targetText ?? '').split('\n').slice(0, 5).join('\n').slice(0, 400);
    return new vscode.Hover(preview || `\`${resolved.srcUri}\``);
  }
}

class DocsForgeReferenceProvider implements vscode.ReferenceProvider {
  constructor(private root: string) {}

  async provideReferences(
    document: vscode.TextDocument, _position: vscode.Position,
  ): Promise<vscode.Location[]> {
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const targetSrcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    const locations: vscode.Location[] = [];
    if (!targetSrcUri || !fs.existsSync(docsDirAbs)) {
      return locations;
    }
    // Cached file list (FileSystemWatcher-invalidated) instead of a
    // synchronous full-tree walk on every request.
    const files = getDocsCache(this.root).getFiles();
    for (const f of files) {
      const src = readDoc(f.absPath);
      if (!src) {
        continue;
      }
      for (const link of extractLinks(src)) {
        const { target } = splitAnchor(link.dest);
        if (!target) {
          continue;
        }
        const resolved = resolveLinkTarget(docsDirAbs, f.srcUri, target);
        if (resolved && resolved.srcUri === targetSrcUri) {
          const pos = offsetToPosition(src, link.destStart);
          locations.push(new vscode.Location(vscode.Uri.file(f.absPath), pos));
        }
      }
    }
    return locations;
  }
}

class DocsForgeCompletionProvider implements vscode.CompletionItemProvider {
  constructor(private root: string) {}

  async provideCompletionItems(
    document: vscode.TextDocument, position: vscode.Position,
  ): Promise<vscode.CompletionItem[]> {
    const text = document.getText();
    const line = text.split('\n')[position.line] ?? '';
    const before = line.slice(0, position.character);
    // Frontmatter keys/values (manual invoke: no trigger char fires here).
    // The closing `---` line offers nothing.
    const fm = frontmatterRange(text);
    if (fm && position.line > fm.startLine && position.line < fm.endLine) {
      return this.frontmatterCompletions(text, position);
    }
    // Snippet includes: --8<-- "partial (paths resolve against the
    // source file's directory first, then the project root). Suppressed
    // inside fenced code (usually documenting the syntax itself).
    const snip = snippetPathPrefix(before);
    if (snip !== null) {
      if (inFencedCode(text.split('\n'), position.line)) {
        return [];
      }
      return this.snippetCompletions(document, position, snip);
    }
    // Anchors inside a link destination must win over path completion.
    const anch = anchorPrefix(before);
    if (anch !== null) {
      return this.anchorCompletions(document, position, anch);
    }
    const iconMatch = before.match(/:([a-z0-9-]*)$/);
    if (iconMatch) {
      return this.iconCompletions(iconMatch[1]);
    }
    // Link target completion only inside `](…)` of a markdown link — not
    // inside arbitrary parens — so normal typing doesn't pay for a docs walk.
    const partial = linkTargetPrefix(before);
    if (partial === null) {
      return [];
    }
    return this.pathCompletions(document, partial);
  }

  /** Known frontmatter keys + `hide:` / `search:` / `icon:` values. Key
   *  context has no trigger char, so this mostly serves manual invoke
   *  (Ctrl+Space). */
  private async frontmatterCompletions(
    text: string, position: vscode.Position,
  ): Promise<vscode.CompletionItem[]> {
    const lines = text.split('\n');
    const line = lines[position.line] ?? '';
    const before = line.slice(0, position.character);
    if (/^\s{0,3}[A-Za-z_-]*$/.test(before)) {
      return FRONTMATTER_KEYS.map(({ key, detail }) => {
        const item = new vscode.CompletionItem(key, vscode.CompletionItemKind.Property);
        item.insertText = `${key}: `;
        item.filterText = key;
        item.detail = detail;
        return item;
      });
    }
    // Icon values (`icon: material-ho…`): same icon set as `:…:` inline use.
    const iconValue = before.match(/^\s*icon:\s*([A-Za-z0-9/-]*)$/);
    if (iconValue) {
      const themeIcons = await this.findThemeIconsDir();
      if (!themeIcons) {
        return [];
      }
      const items: vscode.CompletionItem[] = [];
      for (const family of ['material', 'lucide', 'fontawesome', 'octicons']) {
        for (const name of this.iconsFor(family, themeIcons)) {
          const value = `${family}/${name}`;
          if (!value.startsWith(iconValue[1]) || items.length >= 50) {
            continue;
          }
          const item = new vscode.CompletionItem(value, vscode.CompletionItemKind.Value);
          item.detail = `${family}/${name}`;
          items.push(item);
        }
      }
      return items;
    }
    // Nearest mapping key above the cursor (e.g. `hide:` / `search:`).
    let parent: string | null = null;
    for (let i = position.line - 1; i >= 0; i--) {
      const km = lines[i].match(/^([A-Za-z_-]+):\s*$/);
      if (km) {
        parent = km[1];
        break;
      }
      if (/^\S/.test(lines[i])) {
        break;
      }
    }
    if (/^\s*hide:\s*(\[[\w\s,"]*)?$/.test(before) || (/^\s*-\s*[\w-]*$/.test(before) && parent === 'hide')) {
      return HIDE_VALUES.map((v) => {
        const item = new vscode.CompletionItem(v, vscode.CompletionItemKind.Value);
        item.detail = 'hide: option';
        return item;
      });
    }
    if (/^\s{2,}[A-Za-z_-]*$/.test(before) && parent === 'search') {
      return SEARCH_CHILD_KEYS.map(({ key, detail }) => {
        const item = new vscode.CompletionItem(key, vscode.CompletionItemKind.Property);
        item.insertText = `${key}: `;
        item.filterText = key;
        item.detail = detail;
        return item;
      });
    }
    return [];
  }

  /** Headings of the link target as `#slug` completions. */
  private anchorCompletions(
    document: vscode.TextDocument, position: vscode.Position,
    anch: { target: string; partial: string },
  ): vscode.CompletionItem[] {
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    let absPath: string | null = null;
    if (!anch.target) {
      absPath = document.uri.fsPath;
    } else if (srcUri) {
      const resolved = resolveLinkTarget(docsDirAbs, srcUri, anch.target);
      if (resolved) {
        absPath = resolved.absPath;
      }
    }
    if (!absPath || !absPath.endsWith('.md') || !fs.existsSync(absPath)) {
      return [];
    }
    const startCh = position.character - anch.partial.length;
    const rules = slugRulesFor(this.root) ?? undefined;
    return matchAnchors(getHeadings(this.root, absPath, rules), anch.partial)
      .slice(0, 50)
      .map((h) => {
        const item = new vscode.CompletionItem(`#${h.slug}`, vscode.CompletionItemKind.Value);
        item.insertText = h.slug;
        item.filterText = h.slug;
        item.detail = h.count > 1 ? `${h.title} (×${h.count})` : h.title;
        item.range = new vscode.Range(position.line, startCh, position.line, position.character);
        return item;
      });
  }

  /** Files for a `--8<-- "…"` include: siblings first, then docs-tree
   *  paths relative to the current file. */
  private snippetCompletions(
    document: vscode.TextDocument, position: vscode.Position, partial: string,
  ): vscode.CompletionItem[] {
    const items: vscode.CompletionItem[] = [];
    const seen = new Set<string>();
    const startCh = position.character - partial.length;
    const push = (name: string, detail: string) => {
      if (seen.has(name) || items.length >= 100) {
        return;
      }
      seen.add(name);
      const item = new vscode.CompletionItem(name, vscode.CompletionItemKind.File);
      item.insertText = name;
      item.filterText = name;
      item.detail = detail;
      item.range = new vscode.Range(position.line, startCh, position.line, position.character);
      items.push(item);
    };
    // Siblings in the source file's directory (any extension), honoring
    // a typed `sub/dir/` prefix. Sandboxed to the workspace root.
    const slash = partial.lastIndexOf('/');
    const dirPart = slash === -1 ? '' : partial.slice(0, slash);
    const seg = slash === -1 ? partial : partial.slice(slash + 1);
    const base = path.dirname(document.uri.fsPath);
    const dir = dirPart ? path.normalize(path.join(base, dirPart)) : base;
    const outside = path.relative(this.root, dir).startsWith('..');
    if (!outside) {
      try {
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
          if (entry.name.startsWith('.') || !entry.name.startsWith(seg)) {
            continue;
          }
          const name = entry.isDirectory() ? `${entry.name}/` : entry.name;
          push(dirPart ? `${dirPart}/${name}` : name, 'sibling file');
        }
      } catch {
        /* unreadable dir → docs-tree candidates only */
      }
    }
    // Docs-tree files, expressed relative to the current file. The cached
    // list is scanned whole (it is already in memory): capping the input
    // would silently drop matches on sites with more files than the cap.
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    if (srcUri && fs.existsSync(docsDirAbs)) {
      const fromDir = path.posix.dirname(srcUri);
      const keepDot = partial.startsWith('.');
      for (const name of snippetDocCandidates(
        getDocsCache(this.root).getFiles(), fromDir, partial, keepDot,
      )) {
        push(name, 'docs file');
        if (items.length >= 100) {
          break;
        }
      }
    }
    return items;
  }

  private async iconCompletions(prefix: string): Promise<vscode.CompletionItem[]> {
    const items: vscode.CompletionItem[] = [];
    const themeIcons = await this.findThemeIconsDir();
    if (!themeIcons) {
      return items;
    }
    // Match the family: `:material-…`, `:lucide-…`, etc.
    const familyMatch = prefix.match(/^(material|lucide|fontawesome|octicons)(?:-|$)/);
    const families = familyMatch ? [familyMatch[1]] : ['material', 'lucide', 'fontawesome', 'octicons'];
    const namePrefix = familyMatch ? prefix.slice(familyMatch[1].length + 1) : prefix;
    for (const family of families) {
      const icons = this.iconsFor(family, themeIcons);
      for (const name of icons) {
        if (!name.startsWith(namePrefix)) {
          continue;
        }
        const item = new vscode.CompletionItem(`:${family}-${name}:`, vscode.CompletionItemKind.Color);
        item.insertText = `:${family}-${name}:`;
        item.detail = `${family}/${name}`;
        item.filterText = `${family}-${name}`;
        items.push(item);
        if (items.length >= 100) {
          return items;
        }
      }
    }
    return items;
  }

  private iconCache = new Map<string, string[]>();

  private iconsFor(family: string, themeIcons: string): string[] {
    const cached = this.iconCache.get(family);
    if (cached) {
      return cached;
    }
    const dir = path.join(themeIcons, family);
    let names: string[] = [];
    if (fs.existsSync(dir)) {
      names = fs.readdirSync(dir)
        .filter((f) => f.endsWith('.svg'))
        .map((f) => f.slice(0, -4));
    }
    this.iconCache.set(family, names);
    return names;
  }

  private iconsDirCache: string | null | undefined;
  /** When the last interpreter probe missed (engine not importable). Misses
   *  retry after this long so a terminal `pip install` starts completing
   *  without a reload; config changes invalidate immediately. */
  private iconsDirMissAt = 0;
  private static readonly ICONS_MISS_TTL_MS = 60000;

  /** Drop cached icon state (e.g. the interpreter changed): a cached miss
   *  must not keep completions empty forever. */
  invalidateIconCaches(): void {
    this.iconsDirCache = undefined;
    this.iconsDirMissAt = 0;
    this.iconCache.clear();
  }

  private async findThemeIconsDir(): Promise<string | null> {
    if (this.iconsDirCache !== undefined) {
      return this.iconsDirCache;
    }
    // Repo checkout layout first (no interpreter probe needed).
    const candidate = path.join(this.root, 'docsforge', 'templates', '.icons');
    if (fs.existsSync(path.join(candidate, 'material'))) {
      this.iconsDirCache = candidate;
      return candidate;
    }
    // Otherwise the installed package behind the workspace interpreter
    // (a bare `<root>/docsforge/...` path never exists in user projects).
    if (Date.now() - this.iconsDirMissAt < DocsForgeCompletionProvider.ICONS_MISS_TTL_MS) {
      return null;
    }
    const found = await installedIconsDir(this.root);
    if (found) {
      this.iconsDirCache = found;
    } else {
      this.iconsDirMissAt = Date.now();
    }
    return found;
  }

  private pathCompletions(
    document: vscode.TextDocument, partial: string,
  ): vscode.CompletionItem[] {
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    if (!fs.existsSync(docsDirAbs)) {
      return [];
    }
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    if (!srcUri) {
      return [];
    }
    // Resolve the typed prefix against the source file's directory so
    // `./` and `../` complete: strip `./`, resolve `../` with posix
    // semantics, reject escapes above the docs root.
    const fromDir = path.posix.dirname(srcUri);
    const keepDot = partial.startsWith('.');
    let lookup = partial.replace(/^\.\//, '');
    if (lookup.startsWith('../') || lookup === '..') {
      lookup = path.posix.normalize(path.posix.join(fromDir, lookup));
      if (lookup.startsWith('../') || path.posix.isAbsolute(lookup)) {
        return [];
      }
    }
    // Cached file list + prefix pruning (no full readdirSync walk per keystroke).
    const files = getDocsCache(this.root).getFiles();
    const names = filterDocsByPrefix(files, lookup, 200);
    return names.map((name) => {
      const display = toRelativeDisplay(name, fromDir, keepDot);
      const item = new vscode.CompletionItem(display, vscode.CompletionItemKind.File);
      item.insertText = display;
      item.detail = name;
      item.filterText = display;
      return item;
    });
  }
}

/** Highlight repeated occurrences of the token under the cursor, and all
 *  links sharing the same destination (Zensical-style "spot repeated"). */
class DocsForgeHighlightProvider implements vscode.DocumentHighlightProvider {
  provideDocumentHighlights(
    document: vscode.TextDocument, position: vscode.Position,
  ): vscode.DocumentHighlight[] {
    const text = document.getText();
    const lines = text.split('\n');
    const line = lines[position.line] ?? '';
    const wordRe = /[A-Za-z0-9_\-.:/]+/g;
    let m: RegExpExecArray | null;
    let word: string | null = null;
    while ((m = wordRe.exec(line)) !== null) {
      if (position.character >= m.index && position.character <= m.index + m[0].length) {
        word = m[0];
        break;
      }
    }
    if (!word) {
      return [];
    }
    const highlights: vscode.DocumentHighlight[] = [];
    // Repeated word occurrences.
    const wRe = new RegExp(word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'g');
    for (let i = 0; i < lines.length; i++) {
      let mm: RegExpExecArray | null;
      wRe.lastIndex = 0;
      while ((mm = wRe.exec(lines[i])) !== null) {
        highlights.push(new vscode.DocumentHighlight(
          new vscode.Range(i, mm.index, i, mm.index + mm[0].length),
        ));
      }
    }
    // Same destination links (e.g. the same anchor linked in many rows).
    if (word.startsWith('#')) {
      for (const link of extractLinks(text)) {
        if (link.dest === word) {
          highlights.push(new vscode.DocumentHighlight(
            new vscode.Range(
              offsetToPosition(text, link.destStart),
              offsetToPosition(text, link.destEnd),
            ),
            vscode.DocumentHighlightKind.Text,
          ));
        }
      }
    }
    return highlights;
  }
}

/** Decorate markdown links with their resolved target (documentLink). */
class DocsForgeDocumentLinkProvider implements vscode.DocumentLinkProvider {
  constructor(private root: string) {}

  provideDocumentLinks(document: vscode.TextDocument): vscode.DocumentLink[] {
    const text = document.getText();
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    if (!srcUri) {
      return [];
    }
    const links: vscode.DocumentLink[] = [];
    for (const link of extractLinks(text)) {
      const { target, anchor } = splitAnchor(link.dest);
      const resolved = target ? resolveLinkTarget(docsDirAbs, srcUri, target) : null;
      const range = new vscode.Range(
        offsetToPosition(text, link.destStart),
        offsetToPosition(text, link.destEnd),
      );
      const dl = new vscode.DocumentLink(
        range,
        resolved && fs.existsSync(resolved.absPath)
          ? vscode.Uri.file(resolved.absPath)
          : undefined,
      );
      dl.tooltip = resolved
        ? `${resolved.srcUri}${anchor ? `#${anchor}` : ''}${fs.existsSync(resolved.absPath) ? '' : ' (broken)'}`
        : (target ? (isExternalLinkTarget(target) ? 'external link' : 'target escapes docs dir') : 'anchor link');
      links.push(dl);
    }
    return links;
  }
}

/** Quick fixes for broken links (code actions on diagnostics). */
class DocsForgeCodeActionProvider implements vscode.CodeActionProvider {
  constructor(private root: string) {}

  async provideCodeActions(
    document: vscode.TextDocument, range: vscode.Range,
    context: vscode.CodeActionContext,
  ): Promise<vscode.CodeAction[]> {
    const actions: vscode.CodeAction[] = [];
    const text = document.getText();
    const docsDirAbs = path.join(this.root, docsDirFromConfig(this.root));
    const srcUri = srcUriOf(this.root, docsDirAbs, document.uri.fsPath);
    if (!srcUri) {
      return actions;
    }
    const cache = getDocsCache(this.root);
    // All links in the file (handles images, titled links, and multiple
    // links per line — String.match without /g only saw the first).
    const allLinks = extractLinks(text);
    const byLine = new Map<number, typeof allLinks>();
    for (const link of allLinks) {
      const list = byLine.get(link.line) ?? [];
      list.push(link);
      byLine.set(link.line, list);
    }
    // Track which link destinations we've already offered actions for, so a
    // repeated anchor doesn't produce duplicate actions on the same line.
    const seen = new Set<string>();
    const handleLine = (lineNo: number) => {
      const linksOnLine = byLine.get(lineNo) ?? [];
      for (const link of linksOnLine) {
        const dest = link.dest;
        if (seen.has(dest)) {
          continue;
        }
        seen.add(dest);
        const { target, anchor } = splitAnchor(dest);
        if (!target || isExternalLinkTarget(target)) {
          // Anchor-only or external links — nothing to open/fix locally.
          continue;
        }
        // Suggest a fix that points to an existing file with the same name
        // (single cached index lookup, not a readdirSync walk per lightbulb).
        // Only auto-fix when unambiguous: with several same-named files the
        // user must pick, otherwise the lightbulb can repoint at the wrong
        // file.
        const wanted = path.posix.basename(target);
        const candidates = cache.findByName(wanted).filter((c) => c !== target);
        if (candidates.length === 1) {
          const fix = new vscode.CodeAction(
            `Fix link: use ${candidates[0]}`,
            vscode.CodeActionKind.QuickFix,
          );
          const newTarget = relativeLinkTarget(srcUri, candidates[0], anchor);
          const span = linkDestEditRange(link);
          const linkPos = offsetToPosition(text, span.start);
          const endPos = offsetToPosition(text, span.end);
          fix.edit = new vscode.WorkspaceEdit();
          fix.edit.replace(document.uri, new vscode.Range(linkPos, endPos), newTarget);
          actions.push(fix);
        } else if (candidates.length > 1) {
          const pick = new vscode.CodeAction(
            `Fix link: pick target (${candidates.length} same-named files)…`,
            vscode.CodeActionKind.QuickFix,
          );
          pick.command = {
            command: 'docsforge.pickLinkFix',
            title: 'Pick link target',
            arguments: [{ uri: document.uri.toString(), line: link.line, offset: link.offset, dest }],
          };
          actions.push(pick);
        }
        // Offer to open the target in the editor.
        const open = new vscode.CodeAction('Open link target', vscode.CodeActionKind.QuickFix);
        open.command = {
          command: 'docsforge.openLinkTarget',
          title: 'Open link target',
          arguments: [{ uri: document.uri.toString(), dest }],
        };
        actions.push(open);
      }
    };

    // Diagnostic-driven: every broken link occurrence gets its own actions
    // (repeated anchors emit a diagnostic per line, so all lightbulbs show).
    for (const diag of context.diagnostics) {
      handleLine(diag.range.start.line);
    }
    // Also handle the line under the cursor even without a diagnostic, so the
    // lightbulb appears on any link (e.g. before the first build writes
    // validation.json, or for a link not covered by validation).
    handleLine(range.start.line);
    // Feature #3: "Fix all broken links in file" — one action that applies
    // every unambiguous auto-fixable link correction across the document
    // (one entry per occurrence, not per distinct dest, so repeats are all
    // fixed). Ambiguous same-named files are skipped here — use the
    // per-link picker for those.
    const fixes: Array<{ uri: vscode.Uri; range: vscode.Range; newText: string }> = [];
    for (const link of allLinks) {
      const dest = link.dest;
      const { target, anchor } = splitAnchor(dest);
      if (!target || isExternalLinkTarget(target)) {
        continue;
      }
      const resolved = resolveLinkTarget(docsDirAbs, srcUri, target);
      if (resolved && fs.existsSync(resolved.absPath)) {
        continue; // not broken
      }
      const wanted = path.posix.basename(target);
      const candidates = cache.findByName(wanted).filter((c) => c !== target);
      if (candidates.length !== 1) {
        continue;
      }
      const newTarget = relativeLinkTarget(srcUri, candidates[0], anchor);
      const span = linkDestEditRange(link);
      const linkPos = offsetToPosition(text, span.start);
      const endPos = offsetToPosition(text, span.end);
      fixes.push({
        uri: document.uri,
        range: new vscode.Range(linkPos, endPos),
        newText: newTarget,
      });
    }
    if (fixes.length > 1) {
      const fixAll = new vscode.CodeAction(
        `Fix all broken links (${fixes.length})`,
        vscode.CodeActionKind.QuickFix,
      );
      const edit = new vscode.WorkspaceEdit();
      for (const f of fixes) {
        edit.replace(f.uri, f.range, f.newText);
      }
      fixAll.edit = edit;
      actions.push(fixAll);
    }
    return actions;
  }
}

/** Format markdown: normalize trailing whitespace and blank-line runs. */
class DocsForgeFormattingProvider implements vscode.DocumentFormattingEditProvider {
  provideDocumentFormattingEdits(document: vscode.TextDocument): vscode.TextEdit[] {
    const text = document.getText();
    const formatted = formatMarkdown(text);
    if (formatted === text) {
      return [];
    }
    const full = new vscode.Range(document.positionAt(0), document.positionAt(text.length));
    return [vscode.TextEdit.replace(full, formatted)];
  }
}

/** Register all providers for a workspace root. */
export function registerProviders(context: vscode.ExtensionContext, root: string): void {
  // RelativePattern, not `${root}/**/*.md`: a Windows root like `C:\work`
  // lands backslashes in the glob, which VS Code's glob parser reads as
  // escapes, so the selector never matched and every provider stayed silent.
  const sel: vscode.DocumentSelector = {
    scheme: 'file',
    language: 'markdown',
    pattern: new vscode.RelativePattern(root, '**/*.md'),
  };

  // Warm the cached docs list and invalidate it on md create/delete (debounced).
  getDocsCache(root).ensureWatcher(context);

  const completionProvider = new DocsForgeCompletionProvider(root);
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((e) => {
      // Interpreter switches (including our own installs, which update
      // rememberedPython) invalidate icon completions for this root.
      if (e.affectsConfiguration('docsforge')) {
        completionProvider.invalidateIconCaches();
      }
    }),
  );

  context.subscriptions.push(
    vscode.languages.registerDocumentSymbolProvider(sel, new DocsForgeDocumentSymbolProvider()),
    vscode.languages.registerFoldingRangeProvider(sel, new DocsForgeFoldingProvider()),
    vscode.languages.registerDefinitionProvider(sel, new DocsForgeDefinitionProvider(root)),
    vscode.languages.registerHoverProvider(sel, new DocsForgeHoverProvider(root)),
    vscode.languages.registerReferenceProvider(sel, new DocsForgeReferenceProvider(root)),
    vscode.languages.registerCompletionItemProvider(sel, completionProvider, ':', '(', '/', '#', '"'),
    vscode.languages.registerDocumentHighlightProvider(sel, new DocsForgeHighlightProvider()),
    vscode.languages.registerDocumentLinkProvider(sel, new DocsForgeDocumentLinkProvider(root)),
    vscode.languages.registerCodeActionsProvider(sel, new DocsForgeCodeActionProvider(root)),
    vscode.languages.registerDocumentFormattingEditProvider(sel, new DocsForgeFormattingProvider()),
  );
}

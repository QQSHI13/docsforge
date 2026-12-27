/**
 * Rename commands:
 *  - "DocsForge: Rename Document" — renames a markdown doc and rewrites every
 *    link that points to it (and to its anchors) across the docs tree.
 *  - "DocsForge: Rename Anchor" — renames a heading and rewrites every link
 *    that points to its anchor slug.
 * The pure edit computation lives in links.ts (vscode-free, unit-tested).
 */
import * as vscode from 'vscode';
import * as fs from 'fs';
import * as path from 'path';
import {
  extractHeadings,
  docsDirFromConfig,
  slugifyHeading,
  slugRulesFor,
  sanitizePageName,
  computeDocumentRename,
  computeFolderRename,
  computeAnchorRenameEdits,
  renameHeadingLine,
  isFolderRenameEvent as isFolderRenameEventPure,
  findRenameCollision as findRenameCollisionPure,
} from './links';

/** Re-exported pure helpers (canonical implementations live in links.ts). */
export const isFolderRenameEvent = isFolderRenameEventPure;
export const findRenameCollision = findRenameCollisionPure;

/** Workspace root owning `uri` (workspace folder containing it, else fallback root). */
function rootForUri(uri: vscode.Uri | undefined, fallbackRoot: string): string {
  if (!uri) {
    return fallbackRoot;
  }
  const folder = vscode.workspace.getWorkspaceFolder(uri);
  if (folder) {
    return folder.uri.fsPath;
  }
  const folders = (vscode.workspace.workspaceFolders ?? [])
    .map((f) => f.uri.fsPath)
    .filter((p) => uri.fsPath === p || uri.fsPath.startsWith(p + path.sep))
    .sort((a, b) => b.length - a.length);
  return folders[0] ?? fallbackRoot;
}

/** Register the rename commands ONCE (never per root: duplicate command IDs overwrite each other). */
export function registerRenameCommands(
  context: vscode.ExtensionContext, defaultRoot: string,
): void {
  context.subscriptions.push(
    vscode.commands.registerCommand('docsforge.renameDocument', async (uri?: vscode.Uri) => {
      const target = uri ?? vscode.window.activeTextEditor?.document.uri;
      if (!target) {
        vscode.window.showWarningMessage('DocsForge: open a document to rename.');
        return;
      }
      const workspaceRoot = rootForUri(target, defaultRoot);
      const docsDirAbs = path.join(workspaceRoot, docsDirFromConfig(workspaceRoot));
      const rel = path.relative(docsDirAbs, target.fsPath);
      if (rel.startsWith('..') || path.isAbsolute(rel) || !rel.endsWith('.md')) {
        vscode.window.showWarningMessage('DocsForge: the document is not inside the docs directory.');
        return;
      }
      const oldSrcUri = rel.split(path.sep).join('/');
      // If we're editing a translation (foo.zh.md), offer the base name so the
      // whole document (all locale variants) is renamed together.
      const oldBase = oldSrcUri.replace(/(\.[a-z]{2}(?:-[a-z]{2})?)?\.md$/i, '');
      const newName = await vscode.window.showInputBox({
        prompt: 'New document name (relative to docs/, without locale suffix)',
        value: oldBase,
        // Same sandbox as scaffolding: reject `..`, absolute paths and
        // characters illegal on major filesystems, so a rename can never
        // move a file outside the docs directory.
        validateInput: (v) => {
          if (!v?.trim()) {
            return 'Name is required';
          }
          return sanitizePageName(v.trim().replace(/\.md$/i, '')) ? null : 'Invalid name (no ../, absolute paths, or <>:"|?*)';
        },
      });
      if (!newName?.trim() || newName.trim() === oldBase) {
        return;
      }
      const newBase = sanitizePageName(newName.trim().replace(/\.md$/i, ''))!.replace(/\.md$/, '');
      const { files, edits } = computeDocumentRename(workspaceRoot, oldSrcUri, newBase);
      if (!files.size) {
        vscode.window.showWarningMessage('DocsForge: no files matched the rename.');
        return;
      }
      // Pre-validate ALL targets before mutating anything: a later collision
      // must not leave earlier files already renamed (non-atomic).
      const collision = findRenameCollision(files);
      if (collision) {
        vscode.window.showErrorMessage(
          `DocsForge: target file already exists: ${path.relative(docsDirAbs, collision)}`,
        );
        return;
      }
      const edit = new vscode.WorkspaceEdit();
      for (const [absPath, fileEdits] of edits) {
        const uri = vscode.Uri.file(absPath);
        const doc = await vscode.workspace.openTextDocument(uri);
        for (const e of fileEdits) {
          const start = doc.positionAt(e.start);
          const end = doc.positionAt(e.end);
          edit.replace(uri, new vscode.Range(start, end), e.text);
        }
      }
      // Apply text edits BEFORE renames: offsets/URIs are pre-rename, and a
      // failed edit aborts before any file moves. A single WorkspaceEdit with
      // renameFile entries is deliberately avoided: renameFile would re-fire
      // onDidRenameFiles and double-apply link updates via registerAutoRename.
      const applied = await vscode.workspace.applyEdit(edit);
      if (!applied) {
        vscode.window.showErrorMessage('DocsForge: rename aborted (could not update links).');
        return;
      }
      // Rename every variant file (base + translations).
      const renamedFiles: string[] = [];
      for (const [oldAbs, newAbs] of files) {
        fs.mkdirSync(path.dirname(newAbs), { recursive: true });
        fs.renameSync(oldAbs, newAbs);
        renamedFiles.push(path.relative(docsDirAbs, newAbs));
      }
      const opened = renamedFiles.find((f) => f.endsWith('.md'));
      if (opened) {
        await vscode.window.showTextDocument(vscode.Uri.file(path.join(docsDirAbs, opened)));
      }
      vscode.window.showInformationMessage(
        `Renamed ${oldBase} → ${newBase}: ${renamedFiles.length} file(s), ` +
          `${edits.size} link edit(s) in ${edits.size} file(s).`,
      );
    }),

    vscode.commands.registerCommand('docsforge.renameAnchor', async (uri?: vscode.Uri) => {
      const editor = vscode.window.activeTextEditor;
      if (!editor) {
        vscode.window.showWarningMessage('DocsForge: open a document to rename an anchor.');
        return;
      }
      const workspaceRoot = rootForUri(uri ?? editor.document.uri, defaultRoot);
      const docsDirAbs = path.join(workspaceRoot, docsDirFromConfig(workspaceRoot));
      const rel = path.relative(docsDirAbs, editor.document.uri.fsPath);
      if (rel.startsWith('..') || path.isAbsolute(rel) || !rel.endsWith('.md')) {
        vscode.window.showWarningMessage('DocsForge: the document is not inside the docs directory.');
        return;
      }
      const docSrcUri = rel.split(path.sep).join('/');
      const headings = extractHeadings(editor.document.getText());
      if (!headings.length) {
        vscode.window.showWarningMessage('DocsForge: no headings found in this document.');
        return;
      }
      // Engine slug rules (the build-written slug-rules.json): derive once so
      // every slug below, and the link rewrite, uses the anchors the build
      // actually emits.
      const rules = slugRulesFor(workspaceRoot) ?? undefined;
      const cursorLine = editor.selection.active.line;
      const cursorHeading = headings.find((h) => h.line === cursorLine);
      const items = headings.map((h, i) => ({
        label: `${'#'.repeat(h.level)} ${h.title}`,
        description: `→ #${slugifyHeading(h.title, rules)}`,
        value: i,
        picked: cursorHeading !== undefined && headings[i].line === cursorHeading.line,
      }));
      const pick = await vscode.window.showQuickPick(items, {
        placeHolder: 'Choose a heading to rename its anchor',
      });
      if (pick === undefined) {
        return;
      }
      const heading = headings[pick.value];
      const oldSlug = slugifyHeading(heading.title, rules);
      const newTitle = await vscode.window.showInputBox({
        prompt: 'New heading text',
        value: heading.title,
      });
      if (!newTitle?.trim() || newTitle === heading.title) {
        return;
      }
      const newSlug = slugifyHeading(newTitle.trim(), rules);
      if (!oldSlug || !newSlug) {
        vscode.window.showWarningMessage(
          `DocsForge: "${newTitle.trim()}" has no usable anchor slug.`,
        );
        return;
      }
      const { edits, ambiguous } = computeAnchorRenameEdits(
        workspaceRoot, docSrcUri, oldSlug, newSlug, heading.line, rules,
      );
      if (ambiguous.length > 1) {
        vscode.window.showWarningMessage(
          `DocsForge: #${oldSlug} appears ${ambiguous.length} times in this document ` +
            `(lines ${ambiguous.map((a) => a.line + 1).join(', ')}). ` +
            'Links to it are ambiguous, so only same-page links after the renamed ' +
            'heading were updated.',
        );
      }
      const edit = new vscode.WorkspaceEdit();
      // Update the heading line itself.
      const line = editor.document.lineAt(heading.line);
      // Replacement FUNCTION, not a string: `$&`, `$1`, `` $` `` etc. in the
      // new title are substitution patterns in a string replacement, so a
      // title like `A $& B` would splat the whole matched heading in.
      const newLineText = renameHeadingLine(line.text, heading.title, newTitle.trim());
      let headingEdited = false;
      if (newLineText !== line.text) {
        edit.replace(editor.document.uri, line.range, newLineText);
        headingEdited = true;
      }
      for (const [absPath, fileEdits] of edits) {
        const uri = vscode.Uri.file(absPath);
        const doc = await vscode.workspace.openTextDocument(uri);
        for (const e of fileEdits) {
          edit.replace(uri, new vscode.Range(doc.positionAt(e.start), doc.positionAt(e.end)), e.text);
        }
      }
      await vscode.workspace.applyEdit(edit);
      const affected = edits.size + (headingEdited ? 1 : 0);
      vscode.window.showInformationMessage(
        `Renamed anchor #${oldSlug} → #${newSlug} in ${docSrcUri} (${affected} edit${affected === 1 ? '' : 's'}).`,
      );
    }),
  );
}

/** Register automatic link/translation updates ONCE for all roots. */
export function registerAutoRename(
  context: vscode.ExtensionContext, defaultRoot: string,
): void {
  context.subscriptions.push(
    vscode.workspace.onDidRenameFiles(async (event) => {
      const edit = new vscode.WorkspaceEdit();
      const messages: string[] = [];
      for (const f of event.files) {
        // Route each rename event to its owning workspace folder.
        const workspaceRoot = rootForUri(f.newUri, rootForUri(f.oldUri, defaultRoot));
        const docsDirAbs = path.join(workspaceRoot, docsDirFromConfig(workspaceRoot));
        const oldRel = path.relative(docsDirAbs, f.oldUri.fsPath);
        const newRel = path.relative(docsDirAbs, f.newUri.fsPath);
        const oldIsDoc = !oldRel.startsWith('..') && !path.isAbsolute(oldRel);
        const newIsDoc = !newRel.startsWith('..') && !path.isAbsolute(newRel);
        if (!oldIsDoc || !newIsDoc) {
          continue;
        }
        const oldSrc = oldRel.split(path.sep).join('/');
        const newSrc = newRel.split(path.sep).join('/');
        // Folder rename: everything under it moves. Stat the NEW uri: the old
        // path no longer exists post-move, so oldUri stat never detects dirs.
        const isFolder = isFolderRenameEvent(f.oldUri.fsPath, f.newUri.fsPath);
        const result = isFolder
          ? computeFolderRename(workspaceRoot, oldSrc, newSrc)
          : computeDocumentRename(workspaceRoot, oldSrc, newSrc.replace(/\.md$/, ''));
        for (const [absPath, fileEdits] of result.edits) {
          const uri = vscode.Uri.file(absPath);
          const doc = await vscode.workspace.openTextDocument(uri);
          for (const e of fileEdits) {
            edit.replace(uri, new vscode.Range(doc.positionAt(e.start), doc.positionAt(e.end)), e.text);
          }
        }
        // Rename companion translation files (base + other locales). VS Code
        // already moved the file the user renamed, so only rename the variants
        // that still exist at their old path.
        if (!isFolder) {
          const renamedCompanions: string[] = [];
          for (const [oldAbs, newAbs] of result.files) {
            if (oldAbs === f.oldUri.fsPath || !fs.existsSync(oldAbs)) {
              continue; // the file VS Code moved, or already gone
            }
            if (fs.existsSync(newAbs)) {
              vscode.window.showWarningMessage(
                `DocsForge: cannot rename ${path.relative(docsDirAbs, oldAbs)} — ` +
                `${path.relative(docsDirAbs, newAbs)} already exists.`,
              );
              continue;
            }
            fs.mkdirSync(path.dirname(newAbs), { recursive: true });
            fs.renameSync(oldAbs, newAbs);
            renamedCompanions.push(path.relative(docsDirAbs, newAbs));
          }
          if (renamedCompanions.length) {
            messages.push(`companions: ${renamedCompanions.join(', ')}`);
          }
        }
        if (result.edits.size) {
          messages.push(`${oldSrc} → ${newSrc}: ${result.edits.size} file(s) updated`);
        }
      }
      if (messages.length) {
        await vscode.workspace.applyEdit(edit);
        vscode.window.showInformationMessage(`DocsForge: ${messages.join('; ')}`);
      }
    }),
  );
}

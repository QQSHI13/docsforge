import * as vscode from 'vscode';
import { spawn } from 'child_process';
import { findConfig } from './pure';
import { DocsForgeLogPanel } from './logPanel';
import { detectEnvironment, ensureDocsforge } from './environment';

const THEME_COLORS = [
  'teal',
  'indigo',
  'blue',
  'green',
  'purple',
  'red',
  'orange',
  'pink',
];

const LANGUAGES = [
  { label: 'English', value: 'en' },
  { label: '中文', value: 'zh' },
  { label: 'Español', value: 'es' },
  { label: 'Français', value: 'fr' },
  { label: 'Deutsch', value: 'de' },
  { label: 'Other', value: 'other' },
];

export class InitWizard {
  /** Resolve a usable Python (installing docsforge if missing), or null. */
  private static async resolvePython(workspaceRoot: string): Promise<string | null> {
    const state = await detectEnvironment(workspaceRoot);
    if (!state.docsforgeVersion) {
      const venvPython = await ensureDocsforge(
        workspaceRoot, state,
        (line) => DocsForgeLogPanel.get().append(line),
      );
      if (!venvPython) {
        return null;
      }
      return venvPython;
    }
    return state.python;
  }

  /** Run the interactive project initialization wizard, matching the CLI
   *  `docsforge init` flow. Accepts a ServerManager so the user can
   *  immediately start the server after creation. */
  static async run(_serverManager?: unknown): Promise<string | undefined> {
    if (!vscode.workspace.isTrusted) {
      vscode.window.showErrorMessage(
        'DocsForge: initializing a project requires a trusted workspace. Trust this workspace and try again.',
      );
      return undefined;
    }
    const folders = vscode.workspace.workspaceFolders ?? [];
    if (!folders.length) {
      vscode.window.showErrorMessage('DocsForge: open a workspace folder first.');
      return undefined;
    }
    const activeUri = vscode.window.activeTextEditor?.document.uri;
    const activeFolder = activeUri ? vscode.workspace.getWorkspaceFolder(activeUri) : undefined;
    let targetFolder: vscode.WorkspaceFolder | undefined = activeFolder;
    if (!targetFolder) {
      if (folders.length > 1) {
        const pick = await vscode.window.showQuickPick(
          folders.map((f) => ({ label: f.name, description: f.uri.fsPath, folder: f })),
          { placeHolder: 'Choose the workspace folder to initialize' },
        );
        if (!pick) { return undefined; }
        targetFolder = pick.folder;
      } else {
        targetFolder = folders[0];
      }
    }
    const workspaceRoot = targetFolder.uri.fsPath;

    const existingConfig = findConfig(workspaceRoot);
    if (existingConfig) {
      vscode.window.showInformationMessage(`DocsForge: ${existingConfig} already exists.`);
      return;
    }

    // --- Step 1: Site name ---
    const siteName = await vscode.window.showInputBox({
      prompt: 'Site name',
      placeHolder: 'My Documentation',
      validateInput: (value) => (value?.trim() ? null : 'Site name is required'),
    });
    if (!siteName) { return; }

    // --- Step 2: Site description ---
    const siteDescription = await vscode.window.showInputBox({
      prompt: 'Site description (optional)',
      placeHolder: 'A short description of the project',
    });

    // --- Step 3: Author / Organization ---
    const authorName = await vscode.window.showInputBox({
      prompt: 'Author / Organization (optional)',
      placeHolder: 'Jane Doe',
    });

    // --- Step 4: Copyright ---
    const currentYear = new Date().getFullYear().toString();
    const copyright = await vscode.window.showInputBox({
      prompt: 'Copyright notice (optional)',
      placeHolder: `Copyright ${currentYear} ${authorName || 'Jane Doe'}`,
    });

    // --- Step 5: Theme color ---
    const themeColor = await vscode.window.showQuickPick(THEME_COLORS, {
      placeHolder: 'Select a theme color',
    });
    if (!themeColor) { return; }

    // --- Step 6: Language ---
    const languagePick = await vscode.window.showQuickPick(LANGUAGES, {
      placeHolder: 'Select a language',
    });
    let language = languagePick?.value ?? 'en';
    if (language === 'other') {
      language = (await vscode.window.showInputBox({
        prompt: 'Language code',
        placeHolder: 'en',
      })) || 'en';
    }

    // --- Step 7: GitHub repository ---
    const repoUrl = await vscode.window.showInputBox({
      prompt: 'GitHub repository URL (optional)',
      placeHolder: 'https://github.com/user/repo',
    });

    // --- Step 8: Site URL ---
    const siteUrl = await vscode.window.showInputBox({
      prompt: 'Public site URL (optional)',
      placeHolder: 'https://example.github.io/project',
    });

    // --- Step 9: Branding assets ---
    const favicon = await vscode.window.showInputBox({
      prompt: 'Path to favicon, relative to docs/ (optional)',
      placeHolder: 'assets/favicon.png',
    });

    const logo = await vscode.window.showInputBox({
      prompt: 'Path to logo, relative to docs/ (optional)',
      placeHolder: 'assets/logo.png',
    });

    // --- Step 10: Privacy mode ---
    const privacyPick = await vscode.window.showQuickPick(
      [
        { label: 'Yes', value: true, description: 'Fetch and inline external assets locally' },
        { label: 'No', value: false, description: 'Use external assets directly' },
      ],
      { placeHolder: 'Enable privacy mode?' }
    );
    if (privacyPick === undefined) { return; }

    // --- Run init via Python CLI ---
    const pythonPath = await this.resolvePython(workspaceRoot);
    if (!pythonPath) { return; }

    const initArgs = JSON.stringify({
      project_directory: workspaceRoot,
      site_name: siteName.trim(),
      site_url: siteUrl?.trim() || null,
      theme_color: themeColor,
      privacy: privacyPick.value,
      author_name: authorName?.trim() || null,
      repo_url: repoUrl?.trim() || null,
      site_description: siteDescription?.trim() || null,
      language,
      copyright: copyright?.trim() || null,
      favicon: favicon?.trim() || null,
      logo: logo?.trim() || null,
    });

    // Use the CLI's `ProjectManager.init()` code path for consistent behavior.
    // We call `docsforge.init.init(**args)` directly — same backend the CLI uses.
    const pythonScript = [
      'import sys, json',
      "from docsforge import init",
      'args = json.loads(sys.argv[1])',
      'init.init(**args)',
    ].join('\n');

    const logPanel = DocsForgeLogPanel.get();
    logPanel.show();
    logPanel.appendLine('Creating DocsForge project...');
    logPanel.appendLine(`$ ${pythonPath} -c "<init script>"`);
    logPanel.appendLine('');

    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: 'Creating DocsForge project...',
        cancellable: true,
      },
      (_progress, token) => new Promise<void>((resolve, reject) => {
        const proc = spawn(pythonPath, ['-c', pythonScript, initArgs], {
          cwd: workspaceRoot,
        });
        let settled = false;
        const kill = () => {
          try { proc.kill('SIGKILL'); } catch { /* already exited */ }
        };
        const sub = token.onCancellationRequested(() => {
          kill();
          if (!settled) { settled = true; sub.dispose(); reject(new Error('DocsForge init cancelled.')); }
        });

        proc.stdout?.on('data', (data: Buffer) => {
          logPanel.append(data.toString());
        });

        let stderr = '';
        proc.stderr?.on('data', (data: Buffer) => {
          if (stderr.length < 65536) {
            stderr += data.toString();
          }
          logPanel.append(data.toString());
        });

        proc.on('error', (err: Error) => {
          kill();
          if (settled) return;
          settled = true;
          sub.dispose();
          const msg = `Failed to run python: ${err.message}. Check "docsforge.pythonPath" in settings.`;
          logPanel.appendLine(msg);
          reject(new Error(msg));
        });

        proc.on('close', (code: number | null) => {
          if (settled) return;
          settled = true;
          sub.dispose();
          if (code === 0) {
            logPanel.appendLine('Project created successfully.');
            resolve();
          } else {
            const msg = stderr.trim() || `docsforge init exited with code ${code}`;
            logPanel.appendLine(`Init failed: ${msg}`);
            reject(new Error(msg));
          }
        });
      })
    );

    const choice = await vscode.window.showInformationMessage(
      'DocsForge project created!',
      'Start Server'
    );
    if (choice === 'Start Server') {
      vscode.commands.executeCommand('docsforge.serve');
    }
    return workspaceRoot;
  }
}

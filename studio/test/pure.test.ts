import * as assert from 'assert';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { CONFIG_FILES, findConfig, hasConfig, extractServerUrl, stripAnsi, venvPythonPath, parseDocsforgeVersion, isEditableDirectUrl, parseSha256Digest, sha256Hex, sha256HexMatches, cleanConfiguredPython, resolveConfiguredPythonPath, isPathInsideDir } from '../src/pure';

describe('pure helpers', () => {
  describe('findConfig / hasConfig', () => {
    let tmp: string;
    beforeEach(() => {
      tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'docsforge-vscode-'));
    });
    afterEach(() => {
      if (tmp) {
        fs.rmSync(tmp, { recursive: true, force: true });
      }
    });

    it('prefers docsforge.yml over docsforge.yaml', () => {
      fs.writeFileSync(path.join(tmp, 'docsforge.yaml'), 'site_name: Y\n');
      fs.writeFileSync(path.join(tmp, 'docsforge.yml'), 'site_name: Y\n');
      assert.strictEqual(findConfig(tmp), 'docsforge.yml');
    });

    it('falls back to docsforge.yaml', () => {
      fs.writeFileSync(path.join(tmp, 'docsforge.yaml'), 'site_name: Y\n');
      assert.strictEqual(findConfig(tmp), 'docsforge.yaml');
    });

    it('returns null when no config present', () => {
      assert.strictEqual(findConfig(tmp), null);
      assert.strictEqual(hasConfig(tmp), false);
    });

    it('hasConfig is true when a config exists', () => {
      fs.writeFileSync(path.join(tmp, 'docsforge.yml'), 'site_name: Y\n');
      assert.strictEqual(hasConfig(tmp), true);
    });

    it('CONFIG_FILES lists both names', () => {
      assert.deepStrictEqual(CONFIG_FILES, ['docsforge.yml', 'docsforge.yaml']);
    });
  });

  describe('extractServerUrl', () => {
    it('extracts the URL from a serve line', () => {
      assert.strictEqual(
        extractServerUrl('INFO - Serving on http://127.0.0.1:8000/'),
        'http://127.0.0.1:8000/'
      );
    });

    it('extracts a subpath URL', () => {
      assert.strictEqual(
        extractServerUrl('Serving on http://0.0.0.0:9000/docs/'),
        'http://0.0.0.0:9000/docs/'
      );
    });

    it('is case-insensitive', () => {
      assert.strictEqual(
        extractServerUrl('serving on http://localhost:8000/'),
        'http://localhost:8000/'
      );
    });

    it('returns null for non-serve lines', () => {
      assert.strictEqual(extractServerUrl('Building documentation...'), null);
      assert.strictEqual(extractServerUrl(''), null);
    });

    it('does not match bare http without the marker', () => {
      assert.strictEqual(extractServerUrl('see http://example.com for info'), null);
    });
  });

  describe('stripAnsi', () => {
    it('strips ANSI color codes', () => {
      assert.strictEqual(
        stripAnsi('\u001b[31mred\u001b[0m and \u001b[1mbold\u001b[0m'),
        'red and bold'
      );
    });

    it('leaves plain text unchanged', () => {
      assert.strictEqual(stripAnsi('Building documentation...'), 'Building documentation...');
    });

    it('strips cursor/position sequences', () => {
      assert.strictEqual(stripAnsi('\u001b[2K\u001b[Ginfo'), 'info');
    });
  });

  describe('venvPythonPath', () => {
    it('returns the bin/python path on posix', () => {
      const expected = process.platform === 'win32'
        ? path.join('root', '.venv', 'Scripts', 'python.exe')
        : path.join('root', '.venv', 'bin', 'python');
      assert.strictEqual(venvPythonPath('root'), expected);
    });
  });

  describe('parseDocsforgeVersion', () => {
    it('parses a plain version', () => {
      assert.strictEqual(parseDocsforgeVersion('12.4.0'), '12.4.0');
    });

    it('parses a dev/suffixed version', () => {
      assert.strictEqual(parseDocsforgeVersion('12.4.0+dev.1\n'), '12.4.0');
    });

    it('keeps prerelease segments so betas compare below stable', () => {
      assert.strictEqual(parseDocsforgeVersion('13.0.0b3'), '13.0.0b3');
      assert.strictEqual(parseDocsforgeVersion('13.0.0-beta.3\n'), '13.0.0-beta.3');
      assert.strictEqual(parseDocsforgeVersion('13.0.0b3+dev.1'), '13.0.0b3');
    });

    it('returns null for garbage', () => {
      assert.strictEqual(parseDocsforgeVersion('Traceback (most recent call last)'), null);
      assert.strictEqual(parseDocsforgeVersion(''), null);
    });
  });

  describe('isEditableDirectUrl', () => {
    it('detects editable installs', () => {
      assert.strictEqual(
        isEditableDirectUrl('{"dir_info": {"editable": true}, "url": "file:///repo"}'),
        true,
      );
    });

    it('rejects non-editable payloads', () => {
      assert.strictEqual(isEditableDirectUrl(''), false);
      assert.strictEqual(
        isEditableDirectUrl('{"url": "https://pypi.org/packages/x"}'),
        false,
      );
      assert.strictEqual(
        isEditableDirectUrl('{"dir_info": {}, "url": "file:///repo"}'),
        false,
      );
    });
  });
});

describe('sha256 digest helpers (VSIX self-update)', () => {
  const hex = 'a'.repeat(64);
  it('parses plain hex and sha256sum two-space / binary format, lowercase-normalized', () => {
    assert.strictEqual(parseSha256Digest(`${hex}\n`), hex);
    assert.strictEqual(parseSha256Digest(`${hex.toUpperCase()}  docsforge-vscode-13.2.0.vsix\n`), hex);
    assert.strictEqual(parseSha256Digest(`${hex} *docsforge-vscode-13.2.0.vsix\n`), hex);
  });

  it('rejects wrong hashes and malformed content', () => {
    assert.strictEqual(parseSha256Digest('deadbeef'), null);
    assert.strictEqual(parseSha256Digest('not a checksum at all'), null);
    assert.strictEqual(parseSha256Digest(''), null);
    assert.strictEqual(parseSha256Digest('g'.repeat(64)), null);
  });

  it('checks expected filename and matches actual bytes', () => {
    const data = Buffer.from('fake vsix bytes');
    const digest = sha256Hex(data);
    assert.strictEqual(sha256HexMatches(data, `${digest}  extension.vsix\n`, 'extension.vsix'), true);
    assert.strictEqual(sha256HexMatches(data, `${digest}  other.vsix\n`, 'extension.vsix'), false);
    assert.strictEqual(sha256HexMatches(Buffer.from('tampered'), `${digest}  extension.vsix`, 'extension.vsix'), false);
    assert.strictEqual(parseSha256Digest(digest, 'other.vsix'), digest); // bare hex has no filename to mismatch
  });
});

describe('python path helpers (environment.ts)', () => {
  it('strips surrounding quotes from configured pythonPath', () => {
    assert.strictEqual(cleanConfiguredPython('  "/opt/my python/bin/python" '), '/opt/my python/bin/python');
    assert.strictEqual(cleanConfiguredPython("'./.venv/bin/python'"), './.venv/bin/python');
  });

  it('resolves relative pythonPath against workspaceRoot, not process cwd', () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'docsforge-py-'));
    try {
      const py = path.join(tmp, '.venv', 'bin', 'python');
      fs.mkdirSync(path.dirname(py), { recursive: true });
      fs.writeFileSync(py, '');
      assert.strictEqual(resolveConfiguredPythonPath('"./.venv/bin/python"', tmp), py);
      assert.strictEqual(resolveConfiguredPythonPath('python', tmp), 'python');
      assert.strictEqual(resolveConfiguredPythonPath('python3', tmp), 'python3');
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  });

  it('isPathInsideDir checks path boundaries, not string prefixes', () => {
    assert.strictEqual(isPathInsideDir('/home/u/.local/lib/python/site-packages/docsforge/__init__.py', '/home/u/.local/lib/python/site-packages'), true);
    assert.strictEqual(isPathInsideDir('/home/u/.local/lib/python/site-packages-evil/x.py', '/home/u/.local/lib/python/site-packages'), false);
    assert.strictEqual(isPathInsideDir('C:\\Users\\U\\Lib\\X.py', 'c:\\users\\u\\lib', 'win32'), true);
  });
});

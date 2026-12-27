"""Optional TikZ diagram compilation to SVG (opt-in, best-effort sandboxed).

Only runs when ``tikz: true`` is explicitly set. LaTeX always runs with
``-no-shell-escape`` and a timeout; on Linux with bubblewrap (``bwrap``)
available it runs inside a filesystem/network namespace with a scrubbed
environment. When ``bwrap`` is missing or namespace setup fails, compilation
NEVER fails due to the sandbox — it degrades to a clean-environment direct
run and logs a warning once per build (local file reads remain possible then,
especially on TeX Live 2026 which ignores ``openin_any``).
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from docsforge.cache import CacheManager, FileHasher

log = logging.getLogger("docsforge.tikz")

# Wall-clock cap for a single LaTeX/converter invocation. A malformed diagram can
# put TeX into an interactive prompt or an unbounded loop; without a cap that
# hangs the whole build forever, since these run inside a thread pool that the
# build waits on. Overridable with DOCSFORGE_TIKZ_TIMEOUT for very large plots.
try:
    TIKZ_TIMEOUT_SECS = max(1, int(os.environ.get("DOCSFORGE_TIKZ_TIMEOUT", "120")))
except ValueError:
    TIKZ_TIMEOUT_SECS = 120

# Default preamble for bare diagram sources (files without a \documentclass).
# Only the tikzpicture / tikzcd / axis body needs to be written; the math
# diagram toolchain (pgfplots, tikz-cd, tkz-euclide, amsmath/amssymb) is
# preloaded so it "just works" for a maths encyclopedia.
DEFAULT_TIKZ_PREAMBLE = (
    "\\documentclass[border=2pt]{standalone}\n"
    "\\usepackage{amsmath}\n"
    "\\usepackage{amssymb}\n"
    "\\usepackage{tikz}\n"
    "\\usepackage{pgfplots}\n"
    "\\pgfplotsset{compat=1.18}\n"
    "\\usepackage{tikz-cd}\n"
    "\\usepackage{tkz-euclide}\n"
)


def _wrap_with_preamble(tex_text: str, extra_preamble: list[str] | None = None) -> str:
    """Wrap bare diagram content in a standalone document.

    Files without a ``\\documentclass`` (just a ``\\begin{tikzpicture}`` or
    other picture body) get the default math preamble, so the source stays
    minimal. Full documents pass through unchanged. Extra preamble lines from
    the ``tikz_preamble`` config option are injected after the defaults, before
    ``\\begin{document}``.
    """
    if any(
        line.strip().startswith("\\documentclass") or "\\begin{document}" in line
        for line in tex_text.splitlines()
    ):
        return tex_text
    lines = [DEFAULT_TIKZ_PREAMBLE]
    if extra_preamble:
        lines.append("\n".join(line.strip() for line in extra_preamble))
    lines.append("\\begin{document}\n")
    lines.append(tex_text)
    lines.append("\n\\end{document}")
    return "\n".join(lines)


def _has_tool(name: str) -> bool:
    """Check if a command-line tool is available."""
    return shutil.which(name) is not None


_BWRAP_CACHE: tuple[bool, str | None] | None = None
_BWRAP_LOCK = threading.Lock()


def _bwrap_support() -> str | None:
    """Return ``bwrap`` path when user-namespace sandboxing works, else None."""
    global _BWRAP_CACHE  # noqa: PLW0603
    with _BWRAP_LOCK:
        if _BWRAP_CACHE is not None:
            return _BWRAP_CACHE[1]
        exe = shutil.which("bwrap") if sys.platform.startswith("linux") else None
        supported = False
        if exe:
            try:
                probe_args = [exe, "--unshare-user", "--ro-bind", "/usr", "/usr"]
                for libdir in ("/lib", "/lib64"):
                    if Path(libdir).exists():
                        probe_args += ["--ro-bind", libdir, libdir]
                probe = subprocess.run(
                    [*probe_args, "/usr/bin/true"],
                    capture_output=True, timeout=10, check=False,
                )
                supported = probe.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                supported = False
        _BWRAP_CACHE = (supported, exe if supported else None)
        return _BWRAP_CACHE[1]


def _sandbox_cmd(cmd: list[str], *, cwd: Path | None, bind_paths: list[Path]) -> list[str]:
    """Wrap a LaTeX invocation in a filesystem namespace when available.

    TeX Live 2026 removed enforcement of ``openin_any`` (it is a documented
    no-op in texmf.cnf), so ``-cnf-line=openin_any=p`` alone cannot stop an
    untrusted ``.tex`` file from reading host secrets via ``\\openin``/``\\input``.
    Inside bubblewrap the process sees only read-only system/toolchain dirs,
    empty tmpfs mounts over ``/etc``, ``/home``, ``/root`` and ``/var``, and its
    own working directories — never the user's home, SSH keys or env secrets.
    """
    bwrap = _bwrap_support()
    if not bwrap:
        return cmd
    argv = [
        bwrap, "--unshare-user", "--unshare-pid", "--unshare-net", "--die-with-parent",
        "--ro-bind", "/usr", "/usr",
    ]
    for p in ("/lib", "/lib64", "/lib32"):
        if Path(p).exists():
            argv += ["--ro-bind", p, p]
    argv += ["--tmpfs", "/tmp", "--tmpfs", "/etc", "--tmpfs", "/home", "--tmpfs", "/root", "--tmpfs", "/var"]
    for p in ("/etc/texmf", "/etc/fonts"):
        if Path(p).exists():
            argv += ["--ro-bind", p, p]
    if Path("/var/lib/texmf").exists():
        argv += ["--ro-bind", "/var/lib/texmf", "/var/lib/texmf"]
    for bp in dict.fromkeys(Path(p).resolve() for p in bind_paths):
        if bp.exists():
            argv += ["--bind", str(bp), str(bp)]
    work = str(cwd) if cwd is not None else (str(bind_paths[0]) if bind_paths else "/tmp")
    if Path("/opt").exists():
        argv += ["--ro-bind", "/opt", "/opt"]
    argv += [
        "--chdir", work,
        "--clearenv",
        "--setenv", "PATH", os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin"),
        "--setenv", "HOME", work,
        "--setenv", "TMPDIR", "/tmp",
        "--", *cmd,
    ]
    return argv


_SANDBOX_WARNED = False


def _warn_sandbox_unavailable_once(reason: str) -> None:
    """Warn once per build that TikZ runs without filesystem namespace isolation."""
    global _SANDBOX_WARNED  # noqa: PLW0603
    if not _SANDBOX_WARNED:
        _SANDBOX_WARNED = True
        log.warning(
            f"TikZ running WITHOUT bubblewrap sandbox ({reason}). Diagrams still "
            "compile with -no-shell-escape, a scrubbed environment and a timeout, "
            "but LaTeX file reads (\\input/\\openin) are NOT isolated from local "
            "files (TeX Live 2026 ignores openin_any). Install 'bubblewrap' on "
            "Linux for full isolation, or only compile trusted .tex files."
        )


def _clean_env(cwd: Path | None) -> dict[str, str]:
    """Minimal environment for non-sandboxed LaTeX runs.

    Drops tokens/secrets (GITHUB_TOKEN, SSH_AUTH_SOCK, cloud keys) so they
    cannot be read out of /proc/self/environ by untrusted TeX, while keeping
    the OS variables LaTeX needs to find its toolchain and dynamic loader.
    """
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd) if cwd is not None else tempfile.gettempdir(),
    }
    for key in ("TMPDIR", "TEMP", "TMP", "SystemRoot", "windir", "LANG", "LC_ALL"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _spawn(cmd: list[str], *, cwd: Path | None, env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=TIKZ_TIMEOUT_SECS,
        check=False,
        env=env,
    )


def _run_tool(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    name: str,
    sandbox_paths: list[Path] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    """Run a toolchain command under TIKZ_TIMEOUT_SECS, never failing on sandbox gaps.

    Runs inside bubblewrap when available and working. When bubblewrap is
    missing (macOS, Windows, slim containers) OR a sandboxed invocation fails
    to run, degrades gracefully to a normal invocation with a scrubbed
    environment, ``-no-shell-escape`` and a timeout — logging a warning so the
    caller always gets a diagram (or a genuine LaTeX result) instead of a skip.
    """
    wrapped: list[str] | None = None
    if sandbox_paths is not None:
        bwrap = _bwrap_support()
        if bwrap:
            wrapped = _sandbox_cmd(cmd, cwd=cwd, bind_paths=sandbox_paths)
        else:
            _warn_sandbox_unavailable_once("bubblewrap not installed or user namespaces disabled")

    if wrapped is not None:
        try:
            result = _spawn(wrapped, cwd=cwd, env=None)
            # ONLY retry unsandboxed when bubblewrap itself failed to set up
            # the namespace — identified by bwrap's own "bwrap: ..." stderr
            # error line. NEVER retry on a LaTeX non-zero exit inside bwrap:
            # a file or path hidden by the sandbox (e.g. /etc/hostname) would
            # fail inside bwrap and then leak if re-run unsandboxed (sandbox
            # oracle escape). Genuine LaTeX errors inside bwrap are returned.
            if result.returncode != 0 and (result.stderr or "").lstrip().startswith("bwrap:"):
                _warn_sandbox_unavailable_once("bubblewrap namespace setup failed; running unsandboxed")
            else:
                return result
        except (OSError, subprocess.TimeoutExpired) as e:
            # Only OSError from spawning bwrap itself reaches here safely
            # because TimeoutExpired would also catch a hanging TeX process:
            # catch OSError separately and never retry timeouts unsandboxed.
            if isinstance(e, subprocess.TimeoutExpired):
                log.warning(
                    f"{cmd[0]} timed out after {TIKZ_TIMEOUT_SECS}s for {name} (sandboxed); skipping. "
                    "Set DOCSFORGE_TIKZ_TIMEOUT to raise the limit."
                )
                return None
            _warn_sandbox_unavailable_once("bwrap failed to execute; running unsandboxed")

    try:
        return _spawn(cmd, cwd=cwd, env=_clean_env(cwd))
    except subprocess.TimeoutExpired:
        log.warning(
            f"{cmd[0]} timed out after {TIKZ_TIMEOUT_SECS}s for {name}; skipping. "
            "Set DOCSFORGE_TIKZ_TIMEOUT to raise the limit."
        )
        return None
    except OSError as e:
        log.warning(f"Could not run {cmd[0]} for {name}: {e}")
        return None


def _run_dvisvgm(input_file: Path, output_path: Path, cwd: Path, name: str) -> bool:
    """Convert a DVI/PDF to SVG with dvisvgm.

    Fonts are embedded (text stays selectable/searchable in the SVG); if that
    fails (minimal TeX installs without the font sets), falls back to
    ``--no-fonts`` so the diagram still compiles with text drawn as paths.
    """
    for extra in ([], ["--no-fonts"]):
        result = _run_tool(
            ["dvisvgm", *extra, "--output=" + str(output_path), str(input_file)],
            cwd=cwd,
            name=name,
            sandbox_paths=[cwd, output_path.parent],
        )
        if result is None:
            # Timed out or unrunnable; _run_tool already warned.
            return False
        if result.returncode == 0:
            if extra:
                log.warning(
                    f"dvisvgm font embedding failed for {name}; fell back to "
                    "--no-fonts (text rendered as paths). Install "
                    "texlive-fonts-recommended for selectable text."
                )
            return True
    log.warning(f"dvisvgm failed for {name}: {result.stderr[:200]}")
    return False


def _needs_rebuild(
    tex_path: Path,
    output_path: Path,
    current_hash: str | None = None,
    cached_hash: str | None = None,
) -> bool:
    """Check if a tex file needs recompilation.

    Content-based when hashes are supplied (output missing or the effective
    source — tex plus preamble — changed), falling back to mtime comparison
    for callers without a hash cache. Content hashing makes the cache
    survive git checkouts and CI restores, where every source mtime is
    bumped to checkout time and mtime comparison would recompile everything.
    """
    if not output_path.exists():
        return True
    if current_hash is not None and cached_hash is not None:
        return current_hash != cached_hash
    return tex_path.stat().st_mtime > output_path.stat().st_mtime


def _compile_tex_to_svg(
    tex_path: Path,
    output_path: Path,
    preamble: list[str] | None = None,
    cached_hash: str | None = None,
    output_lock: threading.Lock | None = None,
) -> bool:
    """Compile a single .tex file to SVG.

    Returns True on success, False on failure.
    """
    with output_lock or contextlib.nullcontext():
        return _compile_tex_to_svg_locked(tex_path, output_path, preamble, cached_hash)


def _compile_tex_to_svg_locked(
    tex_path: Path, output_path: Path, preamble: list[str] | None = None, cached_hash: str | None = None
) -> bool:
    tex_path = tex_path.resolve()
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Only compile files that contain a TikZ picture or live under a tikz/ directory.
    try:
        tex_text = tex_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        tex_text = ""
    under_tikz_dir = any(part == "tikz" for part in tex_path.parent.parts)
    if "\\begin{tikzpicture}" not in tex_text and not under_tikz_dir:
        log.debug(f"Skipping {tex_path.name}: not a TikZ file")
        return False

    # The effective source includes the preamble, so preamble edits (and
    # default-preamble changes between versions) invalidate the cache too.
    wrapped = _wrap_with_preamble(tex_text, preamble)
    current_hash = FileHasher.hash_string(wrapped)

    # Skip if output is up to date
    if not _needs_rebuild(tex_path, output_path, current_hash, cached_hash):
        log.debug(f"Skipping {tex_path.name} (SVG up to date)")
        return True

    with tempfile.TemporaryDirectory() as raw_tmpdir:
        tmpdir = Path(raw_tmpdir)
        temp_tex = tmpdir / tex_path.name
        temp_tex.write_text(wrapped, encoding="utf-8")

        # Determine which tools to use
        has_latex = _has_tool("latex")
        has_pdflatex = _has_tool("pdflatex")
        has_dvisvgm = _has_tool("dvisvgm")
        has_pdf2svg = _has_tool("pdf2svg")

        if has_latex and has_dvisvgm:
            # Path: latex -> dvi -> dvisvgm -> svg
            result = _run_tool(
                [
                    "latex", "-no-shell-escape", "-cnf-line=openin_any=p",
                    "-interaction=nonstopmode", "-halt-on-error", temp_tex.name,
                ],
                cwd=tmpdir,
                name=tex_path.name,
                sandbox_paths=[tmpdir],
            )
            if result is None:
                return False
            if result.returncode != 0:
                err = result.stderr[:500] if result.stderr else result.stdout[:500]
                log.warning(f"latex failed for {tex_path.name}: {err}")
                return False

            dvi_file = tmpdir / temp_tex.with_suffix(".dvi").name
            if not dvi_file.exists():
                log.warning(f"No DVI produced for {tex_path.name}")
                return False

            if not _run_dvisvgm(dvi_file, output_path, tmpdir, tex_path.name):
                return False

        elif has_pdflatex and has_pdf2svg:
            # Path: pdflatex -> pdf -> pdf2svg -> svg
            result = _run_tool(
                [
                    "pdflatex", "-no-shell-escape", "-cnf-line=openin_any=p",
                    "-interaction=nonstopmode", "-halt-on-error", temp_tex.name,
                ],
                cwd=tmpdir,
                name=tex_path.name,
                sandbox_paths=[tmpdir],
            )
            if result is None:
                return False
            if result.returncode != 0:
                log.warning(f"pdflatex failed for {tex_path.name}: {result.stderr[:200]}")
                return False

            pdf_file = tmpdir / temp_tex.with_suffix(".pdf").name
            if not pdf_file.exists():
                log.warning(f"No PDF produced for {tex_path.name}")
                return False

            result = _run_tool(
                ["pdf2svg", str(pdf_file), str(output_path)],
                cwd=tmpdir,
                name=tex_path.name,
                sandbox_paths=[tmpdir, output_path.parent],
            )
            if result is None:
                return False
            if result.returncode != 0:
                log.warning(f"pdf2svg failed for {tex_path.name}: {result.stderr[:200]}")
                return False

        elif has_pdflatex and has_dvisvgm:
            # Path: pdflatex -> pdf -> dvisvgm -> svg (dvisvgm 2.0+ supports PDF)
            result = _run_tool(
                [
                    "pdflatex", "-no-shell-escape", "-cnf-line=openin_any=p",
                    "-interaction=nonstopmode", "-halt-on-error", temp_tex.name,
                ],
                cwd=tmpdir,
                name=tex_path.name,
                sandbox_paths=[tmpdir],
            )
            if result is None:
                return False
            if result.returncode != 0:
                log.warning(f"pdflatex failed for {tex_path.name}: {result.stderr[:200]}")
                return False

            pdf_file = tmpdir / temp_tex.with_suffix(".pdf").name
            if not pdf_file.exists():
                log.warning(f"No PDF produced for {tex_path.name}")
                return False

            if not _run_dvisvgm(pdf_file, output_path, tmpdir, tex_path.name):
                return False

        else:
            log.warning(
                f"Cannot compile {tex_path.name}: no LaTeX toolchain found. "
                "Install texlive (e.g., 'apt install texlive texlive-pictures dvisvgm')."
            )
            return False

    if output_path.exists():
        log.info(f"Compiled TikZ: {tex_path.name} -> {output_path}")
        return True
    return False


def compile_tikz_files(config, *, output_to_docs: bool = False) -> list[Path]:
    """Find and compile all .tex files in docs_dir to SVGs.

    If output_to_docs is True, writes SVGs to docs_dir/assets/tikz/ so that
    DocsForge can discover them during markdown processing, and also copies to
    site_dir/assets/tikz/. Otherwise writes only to site_dir/assets/tikz/.

    Returns list of generated SVG paths.
    """
    docs_dir = Path(config.docs_dir)
    site_dir = Path(config.site_dir)
    # When output_to_docs is set, SVGs must be written into the docs tree so
    # they become documentation files: relative links like `assets/tikz/foo.svg`
    # in Markdown then resolve to a real file and get rewritten correctly for
    # the output page (and the build copies them into site_dir automatically).
    # Without the docs-tree write, links stay raw and 404 on the deployed site.
    output_dir = docs_dir / "assets" / "tikz" if output_to_docs else site_dir / "assets" / "tikz"

    # TikZ is opt-in: compiling untrusted .tex files only happens when enabled.
    tikz_config = getattr(config, "tikz", None)
    if tikz_config is not True:
        log.debug("TikZ compilation is not enabled (set tikz: true to opt in)")
        return []

    # Extra preamble lines injected into bare diagram sources (no \documentclass).
    tikz_preamble = getattr(config, "tikz_preamble", None) or []
    if not isinstance(tikz_preamble, list):
        tikz_preamble = []
    elif any(not isinstance(line, str) for line in tikz_preamble):
        log.warning("tikz_preamble must be a list of strings; ignoring non-string entries")
        tikz_preamble = [line for line in tikz_preamble if isinstance(line, str)]

    tex_files = list(docs_dir.rglob("*.tex"))
    if not tex_files:
        return []

    # Two .tex files with the same basename in different subdirs produce the
    # same output SVG name, so the second compile silently overwrites the first.
    seen_svg_names: dict[str, Path] = {}
    for tex_file in tex_files:
        svg_name = tex_file.with_suffix(".svg").name
        if prev := seen_svg_names.get(svg_name):
            log.warning(
                f"TikZ: '{tex_file}' and '{prev}' both produce '{svg_name}'; "
                "one will overwrite the other. Rename one of them."
            )
        else:
            seen_svg_names[svg_name] = tex_file

    # Check for any LaTeX tool
    has_any_latex = _has_tool("latex") or _has_tool("pdflatex")
    has_dvisvgm = _has_tool("dvisvgm")
    has_pdf2svg = _has_tool("pdf2svg")

    if not has_any_latex:
        log.error(
            "TikZ is enabled but no LaTeX toolchain found. "
            "Install texlive (e.g., 'apt install texlive texlive-pictures dvisvgm')."
        )
        return []

    if not (has_dvisvgm or has_pdf2svg):
        log.error(
            "TikZ is enabled but no SVG converter found. "
            "Install dvisvgm or pdf2svg."
        )
        return []

    generated: list[Path] = []
    skipped = 0
    newly_compiled = 0

    # Content-hash cache ({tex path: hash of effective source}) so unchanged
    # diagrams are skipped even when every file's mtime was bumped (git
    # checkout, CI cache restore). Hashes are recorded only for sources that
    # produced an output, so failures retry on the next build.
    cache = CacheManager()
    cached_hashes = cache.get_tikz_hashes()
    new_hashes: dict[str, str] = {}
    # _compile_one runs on a thread pool, so every mutation of the shared
    # counters and hash map goes through this lock.
    results_lock = threading.Lock()
    # Per-output locks: two workers compiling .tex files with the same output
    # SVG name must not run LaTeX concurrently or they clobber each other.
    output_locks: dict[str, threading.Lock] = {}

    def _output_lock(output_path: Path) -> threading.Lock:
        key = str(output_path)
        with results_lock:
            return output_locks.setdefault(key, threading.Lock())

    def _compile_one(tex_file: Path) -> Path | None:
        """Compile a single TikZ file; returns output path or None."""
        nonlocal skipped, newly_compiled
        svg_name = tex_file.with_suffix(".svg").name
        output_path = output_dir / svg_name
        key = str(tex_file.resolve())

        current_hash: str | None = None
        try:
            tex_text = tex_file.read_text(encoding="utf-8", errors="ignore")
            current_hash = FileHasher.hash_string(
                _wrap_with_preamble(tex_text, tikz_preamble)
            )
        except OSError:
            tex_text = ""

        if not _needs_rebuild(tex_file, output_path, current_hash, cached_hashes.get(key)):
            with results_lock:
                skipped += 1
                if current_hash is not None:
                    new_hashes[key] = current_hash
            log.debug(f"Skipping {tex_file.name} (SVG up to date)")
            if output_to_docs:
                site_output = site_dir / "assets" / "tikz" / svg_name
                if not site_output.exists():
                    site_output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(output_path, site_output)
                    log.debug(f"Copied TikZ SVG to site: {site_output}")
            return output_path

        if _compile_tex_to_svg(
            tex_file,
            output_path,
            preamble=tikz_preamble,
            cached_hash=cached_hashes.get(key),
            output_lock=_output_lock(output_path),
        ):
            with results_lock:
                newly_compiled += 1
                if current_hash is not None:
                    new_hashes[key] = current_hash
            if output_to_docs:
                site_output = site_dir / "assets" / "tikz" / svg_name
                site_output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(output_path, site_output)
                log.debug(f"Copied TikZ SVG to site: {site_output}")
            return output_path
        return None

    # Compile in parallel using thread pool (each LaTeX process is CPU-bound but I/O-waiting)
    max_workers = min(config.concurrency, len(tex_files)) if len(tex_files) > 1 else 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(_compile_one, f): f for f in tex_files}
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            if result:
                generated.append(result)

    # Merge with the cached hashes: entries for deleted .tex files must be
    # dropped so the cache doesn't accumulate stale keys forever.
    current_keys = {str(f.resolve()) for f in tex_files}
    merged_hashes = {k: v for k, v in cached_hashes.items() if k in current_keys}
    merged_hashes.update(new_hashes)
    if merged_hashes != cached_hashes:
        cache.set_tikz_hashes(merged_hashes)

    if skipped:
        log.info(
            f"TikZ: {newly_compiled} compiled, {skipped} skipped (up to date), "
            f"{len(generated)} total"
        )
    else:
        log.info(f"TikZ: {newly_compiled} diagrams compiled")

    return generated

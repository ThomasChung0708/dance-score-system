"""CI check for dist/DanceScore.exe: valid PE, every GUI file bundled, --help runs.

Usage: python -X utf8 packaging/verify_exe.py [--sha256]
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dance_results.gui import PAGES, STATIC_ASSETS  # noqa: E402


def bundled_assets() -> set[str]:
    """Every file the GUI serves, read from gui.py so the list cannot go stale."""
    files = set(PAGES.values()) | {file for file, _mime in STATIC_ASSETS.values()}
    return {'dance_results/gui_assets/' + file for file in files}


def verify(exe: Path) -> list[str]:
    from PyInstaller.archive.readers import CArchiveReader

    if not exe.is_file() or exe.stat().st_size <= 0:
        return [f'{exe} is missing or empty']
    with exe.open('rb') as handle:
        if handle.read(2) != b'MZ':
            return [f'{exe} is not a valid PE executable']
    entries = {name.replace('\\', '/') for name in CArchiveReader(str(exe)).toc}
    problems = [f'not bundled: {name}' for name in sorted(bundled_assets() - entries)]
    result = subprocess.run(
        [str(exe), '--help'],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120,
    )
    output = result.stdout + result.stderr
    if result.returncode != 0 or '--database' not in output or '--no-browser' not in output:
        problems.append(f'--help failed (exit {result.returncode}): {output}')
    return problems


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    exe = ROOT / 'dist' / 'DanceScore.exe'
    problems = verify(exe)
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1
    print(f'Verified {exe.name}: {exe.stat().st_size} bytes, {len(bundled_assets())} GUI files bundled, --help ok')
    if '--sha256' in args:
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        exe.with_name(exe.name + '.sha256').write_text(f'{digest}  {exe.name}\n', encoding='ascii')
        print(f'sha256={digest}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

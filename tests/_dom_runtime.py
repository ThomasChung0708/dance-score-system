"""Portable Node and Playwright runtime discovery for browser DOM tests."""
from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
import os
from pathlib import Path
import shutil
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _legacy_runtime_dir(env: Mapping[str, str]) -> Path:
    localappdata = env.get('LOCALAPPDATA')
    base = Path(localappdata) if localappdata else (Path.home() / 'AppData' / 'Local')
    return (
        base.parent.parent
        / '.cache'
        / 'codex-runtimes'
        / 'codex-primary-runtime'
        / 'dependencies'
        / 'node'
    )


@lru_cache(maxsize=1)
def _global_npm_root() -> Path | None:
    npm = shutil.which('npm')
    if not npm:
        return None
    try:
        result = subprocess.run(
            [npm, 'root', '-g'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    root = result.stdout.strip()
    return Path(root) if root else None


def find_node(env: Mapping[str, str] | None = None) -> Path | None:
    environ = os.environ if env is None else env
    candidates: list[Path] = []
    if environ.get('DANCE_NODE'):
        candidates.append(Path(environ['DANCE_NODE']))
    which_node = shutil.which('node')
    if which_node:
        candidates.append(Path(which_node))
    legacy = _legacy_runtime_dir(environ)
    candidates.extend([legacy / 'bin' / 'node.exe', legacy / 'bin' / 'node'])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def find_playwright(
    env: Mapping[str, str] | None = None,
    *,
    workspace_root: Path | None = None,
    global_root: Path | None = None,
) -> Path | None:
    environ = os.environ if env is None else env
    if environ.get('DANCE_PLAYWRIGHT'):
        candidate = Path(environ['DANCE_PLAYWRIGHT'])
        if candidate.exists():
            return candidate
    workspace = REPO_ROOT if workspace_root is None else workspace_root
    workspace_candidate = workspace / 'node_modules' / 'playwright'
    if workspace_candidate.exists():
        return workspace_candidate
    npm_root = _global_npm_root() if global_root is None else global_root
    if npm_root is not None:
        global_candidate = npm_root / 'playwright'
        if global_candidate.exists():
            return global_candidate
    legacy_candidate = _legacy_runtime_dir(environ) / 'node_modules' / 'playwright'
    if legacy_candidate.exists():
        return legacy_candidate
    return None


def require_dom_runtime(test_case: unittest.TestCase) -> tuple[str, Path]:
    node = find_node()
    playwright = find_playwright()
    if node is None or playwright is None:
        test_case.skipTest(
            'Node/Playwright unavailable; set DANCE_NODE to the node executable '
            'and DANCE_PLAYWRIGHT to the playwright node package directory'
        )
    return str(node), playwright

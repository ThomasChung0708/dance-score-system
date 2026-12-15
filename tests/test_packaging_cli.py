"""Tests for packaged CLI encoding, package defaults, and DOM runtime lookup."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import dance_results
import dance_results.__main__ as cli_main

REPO_ROOT = Path(__file__).resolve().parent.parent


def _cp1252_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop('PYTHONUTF8', None)
    env['PYTHONIOENCODING'] = 'cp1252'
    existing = env.get('PYTHONPATH')
    env['PYTHONPATH'] = (
        f'{REPO_ROOT}{os.pathsep}{existing}' if existing else str(REPO_ROOT)
    )
    return env


class PackagingCliTests(unittest.TestCase):
    def test_packaged_entry_help_succeeds_under_cp1252(self):
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'packaging' / 'DanceScore.py'), '--help'],
            env=_cp1252_env(),
            capture_output=True,
            timeout=30,
        )
        stdout = result.stdout.decode('utf-8', errors='replace')
        stderr = result.stderr.decode('utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, stdout + stderr)
        self.assertIn('--database', stdout)
        self.assertIn('--no-browser', stdout)
        self.assertNotIn('UnicodeEncodeError', stderr)

    def test_module_cli_help_and_stderr_succeed_under_cp1252(self):
        help_result = subprocess.run(
            [sys.executable, '-m', 'dance_results', '--help'],
            env=_cp1252_env(),
            capture_output=True,
            timeout=30,
        )
        help_stdout = help_result.stdout.decode('utf-8', errors='replace')
        help_stderr = help_result.stderr.decode('utf-8', errors='replace')
        self.assertEqual(help_result.returncode, 0, help_stdout + help_stderr)
        self.assertIn('--root', help_stdout)
        self.assertNotIn('UnicodeEncodeError', help_stderr)

        with tempfile.TemporaryDirectory() as temp:
            missing_root = Path(temp) / 'missing-song-root'
            error_result = subprocess.run(
                [sys.executable, '-m', 'dance_results', '--root', str(missing_root)],
                env=_cp1252_env(),
                capture_output=True,
                timeout=30,
            )
        error_stderr = error_result.stderr.decode('utf-8', errors='replace')
        self.assertEqual(error_result.returncode, 2, error_stderr)
        self.assertIn('無法完成', error_stderr)
        self.assertNotIn('UnicodeEncodeError', error_stderr)

    def test_package_version_and_cli_default_root(self):
        self.assertEqual(dance_results.__version__, '1.1.3')
        self.assertIsNone(cli_main.DEFAULT_ROOT)
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli_main.main([])
        self.assertEqual(code, 2)
        self.assertIn('--root', stderr.getvalue())


class DomRuntimeResolutionTests(unittest.TestCase):
    def test_playwright_resolution_precedence(self):
        from tests._dom_runtime import find_node, find_playwright

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            env_pw = root / 'env-pw'
            workspace_root = root / 'workspace'
            workspace_pw = workspace_root / 'node_modules' / 'playwright'
            global_root = root / 'global-npm'
            global_pw = global_root / 'playwright'
            localappdata = root / 'user' / 'AppData' / 'Local'
            legacy_node_dir = (
                root / 'user' / '.cache' / 'codex-runtimes'
                / 'codex-primary-runtime' / 'dependencies' / 'node'
            )
            legacy_pw = legacy_node_dir / 'node_modules' / 'playwright'
            legacy_node = legacy_node_dir / 'bin' / 'node.exe'
            env_node = root / 'custom-node.exe'

            for folder in (env_pw, workspace_pw, global_pw, legacy_pw, legacy_node.parent):
                folder.mkdir(parents=True)
            legacy_node.write_text('', encoding='utf-8')
            env_node.write_text('', encoding='utf-8')

            base_env = {'LOCALAPPDATA': str(localappdata)}
            self.assertEqual(
                find_playwright(
                    {**base_env, 'DANCE_PLAYWRIGHT': str(env_pw)},
                    workspace_root=workspace_root,
                    global_root=global_root,
                ),
                env_pw,
            )
            self.assertEqual(
                find_playwright(
                    base_env,
                    workspace_root=workspace_root,
                    global_root=global_root,
                ),
                workspace_pw,
            )
            self.assertEqual(
                find_playwright(
                    base_env,
                    workspace_root=root / 'empty-workspace',
                    global_root=global_root,
                ),
                global_pw,
            )
            self.assertEqual(
                find_playwright(
                    base_env,
                    workspace_root=root / 'empty-workspace',
                    global_root=root / 'empty-global',
                ),
                legacy_pw,
            )
            self.assertIsNone(
                find_playwright(
                    {'LOCALAPPDATA': str(root / 'nobody' / 'AppData' / 'Local')},
                    workspace_root=root / 'empty-workspace',
                    global_root=root / 'empty-global',
                )
            )

            self.assertEqual(
                find_node({**base_env, 'DANCE_NODE': str(env_node)}),
                env_node,
            )
            with patch('tests._dom_runtime.shutil.which', return_value=None):
                self.assertEqual(find_node(base_env), legacy_node)
                self.assertIsNone(
                    find_node({'LOCALAPPDATA': str(root / 'nobody' / 'AppData' / 'Local')})
                )


if __name__ == '__main__':
    unittest.main()

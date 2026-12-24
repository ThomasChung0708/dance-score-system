"""Tests for packaged CLI encoding, package defaults, and DOM runtime lookup."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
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


def _load_packaged_entry():
    spec = importlib.util.spec_from_file_location(
        'dance_score_packaged_entry',
        REPO_ROOT / 'packaging' / 'DanceScore.py',
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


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
        self.assertEqual(dance_results.__version__, '1.4.1')
        self.assertIsNone(cli_main.DEFAULT_ROOT)
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli_main.main([])
        self.assertEqual(code, 2)
        self.assertIn('--root', stderr.getvalue())

    def test_packaged_run_logs_nonzero_exit_and_unexpected_exception(self):
        entry = _load_packaged_entry()
        with tempfile.TemporaryDirectory() as temp:
            temp_data = Path(temp) / 'data'
            log_path = temp_data / 'dancescore-startup.log'

            with patch.object(entry, 'data_dir', return_value=temp_data), patch.object(
                entry, '_owns_standalone_console', return_value=False
            ):
                with patch.object(entry, 'main', return_value=2):
                    code = entry.run(['--no-browser'])
                self.assertEqual(code, 2)
                self.assertTrue(log_path.is_file())
                content = log_path.read_text(encoding='utf-8')
                self.assertIn('exit_code=2', content)
                self.assertIn('--no-browser', content)

                stderr = StringIO()
                with redirect_stderr(stderr), patch.object(
                    entry, 'main', side_effect=RuntimeError('模擬啟動失敗')
                ):
                    code = entry.run(['--port', '0'])
                self.assertEqual(code, 1)
                self.assertIn('RuntimeError: 模擬啟動失敗', stderr.getvalue())
                content = log_path.read_text(encoding='utf-8')
                self.assertIn('RuntimeError: 模擬啟動失敗', content)

                size_before_excluded = log_path.stat().st_size
                with patch.object(entry, 'main', side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        entry.run([])
                with patch.object(entry, 'main', side_effect=SystemExit(0)):
                    with self.assertRaises(SystemExit) as exited:
                        entry.run(['--help'])
                self.assertEqual(exited.exception.code, 0)
                with patch.object(entry, 'main', side_effect=SystemExit(None)):
                    with self.assertRaises(SystemExit) as exited_none:
                        entry.run([])
                self.assertIsNone(exited_none.exception.code)
                self.assertEqual(log_path.stat().st_size, size_before_excluded)

            unwritable_parent = Path(temp) / 'file-not-dir'
            unwritable_parent.write_text('x', encoding='utf-8')
            with patch.object(
                entry, 'data_dir', return_value=unwritable_parent / 'data'
            ), patch.object(
                entry, '_owns_standalone_console', return_value=False
            ), patch.object(
                entry, 'main', return_value=2
            ):
                self.assertEqual(entry.run(['--no-browser']), 2)

    def test_packaged_compact_and_restore_skip_the_gui(self):
        from dance_results.database import LibraryDatabase

        entry = _load_packaged_entry()
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / 'data' / 'library.sqlite3'
            LibraryDatabase(database).connection.close()
            saved = Path(temp) / 'saved.sqlite3'
            with patch.object(entry, 'main', side_effect=AssertionError('GUI started')), patch.object(
                entry, 'data_dir', return_value=Path(temp) / 'data'
            ):
                for argv, code, text in (
                    (['--compact', '--database', str(database)], 0, '已是精簡狀態'),
                    (['--restore', str(saved), '--database', str(database)], 2, '還原失敗'),
                    (['--compact', '--database', str(Path(temp) / 'missing.sqlite3')], 2, '壓縮失敗'),
                ):
                    stdout = StringIO()
                    with self.subTest(argv=argv), redirect_stdout(stdout):
                        self.assertEqual(entry.run(argv), code)
                    self.assertIn(text, stdout.getvalue())
                shutil.copy2(database, saved)
                stdout = StringIO()
                with redirect_stdout(stdout):
                    self.assertEqual(
                        entry.run(['--restore', str(saved), '--database', str(database)]), 0
                    )
                self.assertIn('已從備份還原資料庫', stdout.getvalue())
                self.assertIn('還原前的資料庫備份', stdout.getvalue())
            self.assertFalse((Path(temp) / 'data' / 'dancescore-startup.log').exists())

    def test_owns_standalone_console_and_pause_behavior(self):
        entry = _load_packaged_entry()

        class _FakeStdin:
            def __init__(self, tty: bool):
                self._tty = tty

            def isatty(self) -> bool:
                return self._tty

        def _fake_ctypes(process_count: int):
            kernel32 = types.SimpleNamespace(
                GetConsoleProcessList=lambda buf, length: process_count
            )
            windll = types.SimpleNamespace(kernel32=kernel32)
            return types.SimpleNamespace(
                c_uint32=entry.ctypes.c_uint32,
                windll=windll,
            )

        cases = [
            ('win32', True, _FakeStdin(True), 1, True),
            ('win32', True, _FakeStdin(True), 2, True),
            ('win32', True, _FakeStdin(True), 3, False),
            ('win32', True, _FakeStdin(True), 0, False),
            ('win32', False, _FakeStdin(True), 1, False),
            ('win32', True, _FakeStdin(False), 1, False),
            ('win32', True, None, 1, False),
            ('linux', True, _FakeStdin(True), 1, False),
        ]
        for platform_name, is_frozen, fake_stdin, proc_count, expected in cases:
            with self.subTest(
                platform=platform_name,
                frozen=is_frozen,
                stdin=None if fake_stdin is None else fake_stdin.isatty(),
                proc_count=proc_count,
            ):
                with patch.object(entry.sys, 'platform', platform_name), patch.object(
                    entry, 'frozen', return_value=is_frozen
                ), patch.object(entry.sys, 'stdin', fake_stdin), patch.object(
                    entry, 'ctypes', _fake_ctypes(proc_count)
                ):
                    self.assertEqual(entry._owns_standalone_console(), expected)

        with tempfile.TemporaryDirectory() as temp:
            temp_data = Path(temp) / 'data'
            with patch.object(entry, 'data_dir', return_value=temp_data):
                with patch.object(
                    entry, '_owns_standalone_console', return_value=True
                ), patch.object(entry, 'main', return_value=2), patch(
                    'builtins.input', return_value=''
                ) as mock_input:
                    self.assertEqual(entry.run(['--no-browser']), 2)
                    mock_input.assert_called_once_with('啟動失敗；按 Enter 關閉視窗...')

                with patch.object(
                    entry, '_owns_standalone_console', return_value=True
                ), patch.object(entry, 'main', return_value=2), patch(
                    'builtins.input', side_effect=EOFError
                ) as mock_input_eof:
                    self.assertEqual(entry.run(['--no-browser']), 2)
                    mock_input_eof.assert_called_once_with('啟動失敗；按 Enter 關閉視窗...')

                with patch.object(
                    entry, '_owns_standalone_console', return_value=True
                ), patch.object(entry, 'main', return_value=0), patch(
                    'builtins.input'
                ) as mock_input_ok:
                    self.assertEqual(entry.run(['--no-browser']), 0)
                    mock_input_ok.assert_not_called()

                with patch.object(
                    entry, '_owns_standalone_console', return_value=False
                ), patch.object(entry, 'main', return_value=2), patch(
                    'builtins.input'
                ) as mock_input_non_standalone:
                    self.assertEqual(entry.run(['--no-browser']), 2)
                    mock_input_non_standalone.assert_not_called()

    def test_packaged_entry_failure_in_subprocess_does_not_hang(self):
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            bad_db = temp_path / 'corrupt.sqlite3'
            bad_db.write_text('not a sqlite database', encoding='utf-8')
            temp_data = temp_path / 'data'
            script = (
                'import importlib.util, pathlib, sys; '
                f'spec = importlib.util.spec_from_file_location("entry", {str(REPO_ROOT / "packaging" / "DanceScore.py")!r}); '
                'mod = importlib.util.module_from_spec(spec); '
                'spec.loader.exec_module(mod); '
                f'mod.data_dir = lambda: pathlib.Path({str(temp_data)!r}); '
                f'raise SystemExit(mod.run(["--database", {str(bad_db)!r}, "--no-browser"]))'
            )
            result = subprocess.run(
                [sys.executable, '-c', script],
                env=_cp1252_env(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
            )
            stdout = result.stdout.decode('utf-8', errors='replace')
            stderr = result.stderr.decode('utf-8', errors='replace')
            self.assertEqual(result.returncode, 2, stdout + stderr)
            self.assertIn('正在開啟歌曲資料庫，請稍候...', stdout)
            self.assertIn('無法啟動歌曲庫介面', stdout)
            log_path = temp_data / 'dancescore-startup.log'
            self.assertTrue(log_path.is_file())
            self.assertIn('exit_code=2', log_path.read_text(encoding='utf-8'))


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

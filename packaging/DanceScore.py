"""Entry point of the packaged score tool (DanceScore.exe).

The exe runs the local web GUI, syncing songs and results directly from the
game folder (see BuildExe.cmd). Data is kept in a "data" folder next to the
exe (dance_results/app_paths.py).
"""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import sys
import traceback

from dance_results.app_paths import data_dir, frozen
from dance_results.gui import main


def configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def _owns_standalone_console() -> bool:
    if sys.platform != 'win32' or not frozen():
        return False
    if sys.stdin is None:
        return False
    try:
        if not sys.stdin.isatty():
            return False
    except (OSError, ValueError):
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        process_ids = (ctypes.c_uint32 * 4)()
        count = int(kernel32.GetConsoleProcessList(process_ids, len(process_ids)))
    except (AttributeError, OSError, ValueError):
        return False
    return 1 <= count <= 2


def _write_startup_log(message: str, argv=None) -> None:
    try:
        log_dir = data_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / 'dancescore-startup.log'
        timestamp = datetime.now(timezone.utc).isoformat()
        args_list = list(sys.argv[1:] if argv is None else argv)
        entry = f'[{timestamp}] argv={args_list!r}\n{message.rstrip()}\n\n'
        with log_path.open('a', encoding='utf-8', errors='replace') as handle:
            handle.write(entry)
    except Exception:
        pass


def _pause_before_exit() -> None:
    try:
        input('啟動失敗；按 Enter 關閉視窗...')
    except (EOFError, OSError):
        pass


def run(argv=None) -> int:
    configure_utf8_stdio()
    exit_code = 0
    failure_detail: str | None = None
    try:
        result = main(argv)
        exit_code = 0 if result is None else int(result)
    except KeyboardInterrupt:
        raise
    except SystemExit as exc:
        if exc.code in (0, None):
            raise
        if isinstance(exc.code, int):
            exit_code = exc.code
            failure_detail = f'Startup failed (exit_code={exit_code}).'
        else:
            exit_code = 1
            failure_detail = f'Startup failed (exit_code=1): {exc.code}'
            if sys.stderr is not None:
                print(str(exc.code), file=sys.stderr, flush=True)
    except BaseException:
        exit_code = 1
        tb = traceback.format_exc()
        failure_detail = f'Startup failed (exit_code=1):\n{tb}'
        if sys.stderr is not None:
            print(tb, file=sys.stderr, end='', flush=True)
    else:
        if exit_code != 0:
            failure_detail = f'Startup failed (exit_code={exit_code}).'

    if exit_code != 0:
        if failure_detail is not None:
            _write_startup_log(failure_detail, argv=argv)
        if _owns_standalone_console():
            _pause_before_exit()
    return exit_code


if __name__ == '__main__':
    raise SystemExit(run())

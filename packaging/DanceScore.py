"""Entry point of the packaged score tool (DanceScore.exe).

The exe runs the local web GUI in game folder mode: songs and results are read
straight from the game, so the OCR packages are left out (see BuildExe.cmd).
Data is kept in a "data" folder next to the exe (dance_results/app_paths.py).
"""
import sys

from dance_results.gui import main


def configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def run(argv=None) -> int:
    configure_utf8_stdio()
    return main(argv)


if __name__ == '__main__':
    raise SystemExit(run())

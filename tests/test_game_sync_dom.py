"""Edge DOM check of the game folder dialog: skipped list, report copy, rescan, folder picker."""
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from dance_results.gui import create_server
from test_game_sync import GameFixture, official_line
from tests._dom_runtime import require_dom_runtime


class GameSyncDialogDomTests(unittest.TestCase):
    def test_skipped_records_report_rescan_and_picker(self):
        node, playwright = require_dom_runtime(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        fixture = GameFixture(Path(temporary.name).resolve())
        fixture.append(official_line(perfect=734, maxCombo=700))
        fixture.sync.run_once()
        server = create_server(fixture.database, game_sync=False)
        server.daemon_threads = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [node, str(Path(__file__).with_name('game_sync_dom.cjs')), str(playwright),
                 f'http://127.0.0.1:{server.server_port}', str(fixture.game), temporary.name],
                capture_output=True, text=True, encoding='utf8', timeout=90,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()

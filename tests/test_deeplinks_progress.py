"""Deep links, LV range filter, history show-all toggle and the progress line."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).parent))

from dance_results.gui import create_server
from test_game_sync import GameFixture, external_line, official_line
from tests._dom_runtime import require_dom_runtime


class DeepLinkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.fixture = GameFixture(self.base)
        # Official HARD (LV 18): best, then a worse play (NO_UPDATE), then a new best.
        self.fixture.append(
            official_line(at='2026-11-17T12:00:00Z', perfect=700, cool=47),
            official_line(at='2026-11-17T12:01:00Z', perfect=600, cool=147),
            official_line(at='2026-11-17T12:02:00Z', perfect=740, cool=7),
            external_line(self.fixture, at='2026-11-17T13:00:00Z'),
        )
        self.fixture.sync.run_once()
        self.server = create_server(
            self.fixture.database, monitor_directory=self.base / 'monitor', game_sync=False,
        )
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            self.server.shutdown()
            self.server.server_close()
            thread.join(3)

        self.addCleanup(cleanup)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.song_id = self.get('/api/songs', category='official')['songs'][0]['song_id']

    def get(self, route, **args):
        request = Request(self.url + route + '?' + urlencode(args),
                          headers={'X-Dance-Token': self.server.session_token})
        with urlopen(request) as response:
            return json.load(response)

    def test_lv_range_matches_any_chart_level(self):
        def titles(**args):
            return sorted(s['song_id'] for s in self.get('/api/songs', **args)['songs'])

        everything = titles()
        self.assertEqual([self.song_id], titles(lv_min=13))
        self.assertIn(self.song_id, titles(lv_min=18, lv_max=18))
        self.assertEqual(everything, titles(lv_min=0))
        self.assertEqual([], titles(lv_min=19, lv_max=18))
        # The external song has LV 3 and LV 12 charts; either one is enough.
        self.assertEqual(titles(lv_min=3, lv_max=3), titles(lv_min=12, lv_max=12))
        for bad in ({'lv_min': -1}, {'lv_max': 'x'}):
            with self.subTest(bad=bad), self.assertRaises(HTTPError) as caught:
                self.get('/api/songs', **bad)
            self.assertEqual(400, caught.exception.code)

    def test_history_hides_no_update_unless_all_is_set(self):
        default = self.get('/api/history', song_id=self.song_id)
        shown = self.get('/api/history', song_id=self.song_id, all=1)
        self.assertEqual(2, default['total'])
        self.assertEqual(3, shown['total'])
        hidden = {r['record_id'] for r in shown['records']} - {r['record_id'] for r in default['records']}
        self.assertEqual(['NO_UPDATE'], [r['update_summary']['kind'] for r in shown['records']
                                         if r['record_id'] in hidden])
        # Any other value keeps today's default.
        self.assertEqual(2, self.get('/api/history', song_id=self.song_id, all='yes')['total'])

    def test_browser_deep_links_progress_line_random_and_toggle(self):
        node, playwright = require_dom_runtime(self)
        result = subprocess.run(
            [node, str(Path(__file__).with_name('deeplinks_progress_dom.cjs')), str(playwright),
             self.url, str(self.song_id), str(self.base)],
            capture_output=True, text=True, encoding='utf8', timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()

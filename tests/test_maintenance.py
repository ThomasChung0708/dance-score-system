"""Maintenance page: sizes, one-click compact and the manual update check."""
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from dance_results import __version__, maintenance
from dance_results.database import LibraryDatabase
from dance_results.gui import create_server
from dance_results.library_service import LibraryError
from dance_results.scanner import scan_library
from tests._dom_runtime import require_dom_runtime


def fake_opener(payload):
    def opener(request, timeout):
        opener.request = request
        if isinstance(payload, Exception):
            raise payload
        return io.BytesIO(json.dumps(payload).encode('utf-8'))
    return opener


class CheckUpdateTests(unittest.TestCase):
    def test_reports_newer_same_and_older_versions(self):
        for tag, newer in (('v1.3.0', True), ('v1.2.10', True), ('v1.2.0', False), ('1.1.9', False)):
            with self.subTest(tag=tag):
                opener = fake_opener({'tag_name': tag})
                result = maintenance.check_update('1.2.0', opener=opener)
                self.assertEqual(result['newer'], newer)
                self.assertEqual(result['latest'], tag.lstrip('v'))
                self.assertEqual(result['releases_url'], maintenance.RELEASES_URL)
                self.assertEqual(opener.request.full_url, maintenance.LATEST_RELEASE_API)

    def test_network_and_bad_payload_errors_are_plain_messages(self):
        for payload in (URLError('offline'), {'message': 'Not Found'}, {'tag_name': 'nightly<script>'}):
            with self.subTest(payload=payload), self.assertRaises(LibraryError) as caught:
                maintenance.check_update('1.2.0', opener=fake_opener(payload))
            self.assertEqual(caught.exception.status, 502)


class MaintenanceApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        root = self.base / 'SONG' / 'Pack' / 'Song A'
        root.mkdir(parents=True)
        (root / 'song.sm').write_text('#TITLE:Song A;', encoding='utf-8')
        self.path = self.base / 'data' / 'library.sqlite3'
        with LibraryDatabase(self.path, [self.base / 'SONG']) as library:
            library.sync(scan_library(self.base / 'SONG'))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE scan_runs SET report_json=?", ('{"songs":"' + 'x' * 2_000_000 + '"}',))
            db.commit()
        self.server = create_server(self.path, monitor_directory=self.base / 'monitor', game_sync=False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def call(self, route, body=None):
        request = Request(
            self.url + route,
            data=None if body is None else json.dumps(body).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'X-Dance-Token': self.server.session_token},
        )
        with urlopen(request) as response:
            return json.loads(response.read())

    def test_status_shows_single_source_version_and_sizes(self):
        status = self.call('/api/maintenance')
        self.assertEqual(status['version'], __version__)
        self.assertGreater(status['database_bytes'], 2_000_000)
        self.assertEqual(status['backup_count'], 0)
        html = (Path(maintenance.__file__).with_name('gui_assets') / 'maintenance.html').read_text('utf-8')
        self.assertNotIn(__version__, html)

    def test_compact_backs_up_shrinks_and_keeps_rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            songs = db.execute('SELECT COUNT(*) FROM songs').fetchone()[0]
        result = self.call('/api/maintenance/compact', {})
        self.assertIn('.pre-compact.', result['backup'])
        self.assertTrue(Path(result['backup']).is_file())
        self.assertEqual(result['after']['backup_count'], 1)
        self.assertLess(result['after']['database_bytes'], result['before']['database_bytes'] - 1_500_000)
        self.assertEqual(result['after']['wal_bytes'], 0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM songs').fetchone()[0], songs)
        self.assertIsNone(self.call('/api/maintenance/compact', {})['backup'])
        self.assertEqual(self.call('/api/songs?root_id=1')['total'], songs)

    def test_compact_refuses_while_a_write_is_running(self):
        with self.server.service.write_lock, self.assertRaises(HTTPError) as caught:
            self.call('/api/maintenance/compact', {})
        self.assertEqual(caught.exception.code, 409)
        caught.exception.close()

    def test_update_check_needs_token_and_only_runs_on_post(self):
        with patch.object(maintenance, 'check_update', return_value={'newer': False}) as check:
            self.call('/api/maintenance')
            check.assert_not_called()
            with self.assertRaises(HTTPError) as caught:
                urlopen(Request(self.url + '/api/maintenance/check-update', data=b'{}',
                                headers={'Content-Type': 'application/json'}))
            self.assertEqual(caught.exception.code, 403)
            caught.exception.close()
            check.assert_not_called()
            self.assertEqual(self.call('/api/maintenance/check-update', {}), {'newer': False})
            check.assert_called_once_with()

    def test_browser_panel_compacts_and_shows_update_banner(self):
        node, playwright = require_dom_runtime(self)
        newer = {'current': __version__, 'latest': '9.0.0', 'newer': True,
                 'releases_url': maintenance.RELEASES_URL}
        with patch.object(maintenance, 'check_update', return_value=newer):
            result = subprocess.run(
                [node, str(Path(__file__).with_name('maintenance_dom.cjs')), str(playwright),
                 self.url, __version__, maintenance.RELEASES_URL],
                capture_output=True, text=True, encoding='utf8', timeout=90,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()

"""OCR PlayerSettings hardening tests (split from test_query_performance for R2)."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from dance_results.database import LibraryDatabase
from dance_results.gui import create_server
from dance_results.player_settings import PlayerSettings


class PlayerSettingsHardeningTests(unittest.TestCase):
    def test_corrupt_empty_and_malformed_player_settings_return_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing = PlayerSettings(base / 'missing.json')
            self.assertEqual(missing.get(), 'TC')

            bad_payloads = [
                b'',
                b'   \n',
                b'{not valid json',
                b'\xff\xfe\x00\x01',
                b'[]',
                b'"TC"',
                b'123',
                b'null',
                b'true',
                b'{}',
                b'{"player_name": 123}',
                b'{"player_name": null}',
                b'{"player_name": []}',
                b'{"player_name": ""}',
                b'{"player_name": "   "}',
                json.dumps({'player_name': 'x' * 65}).encode('utf-8'),
            ]
            for index, raw in enumerate(bad_payloads):
                with self.subTest(index=index, raw=raw[:32]):
                    path = base / f'bad-{index}.json'
                    path.write_bytes(raw)
                    self.assertEqual(PlayerSettings(path).get(), 'TC')

            dir_path = base / 'as-dir.json'
            dir_path.mkdir()
            self.assertEqual(PlayerSettings(dir_path).get(), 'TC')

            valid_path = base / 'valid.json'
            valid_path.write_text(json.dumps({'player_name': ' Friend☆ '}), encoding='utf-8')
            self.assertEqual(PlayerSettings(valid_path).get(), 'Friend☆')

    def test_http_pages_do_not_500_when_player_settings_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            db_path = base / 'library.sqlite3'
            with LibraryDatabase(db_path, []):
                pass
            settings_path = db_path.parent / 'player-settings.json'
            server = create_server(db_path, monitor_directory=base / 'monitor', game_sync=False)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}'
            try:
                for label, payload in [
                    ('empty', b''),
                    ('corrupt', b'{broken'),
                    ('non_object', b'["nope"]'),
                    ('bad_type', b'{"player_name": 42}'),
                ]:
                    with self.subTest(case=label):
                        settings_path.write_bytes(payload)
                        for route in ('/', '/history', '/plays'):
                            with urlopen(url + route) as response:
                                self.assertEqual(response.status, 200)
                                body = response.read().decode('utf-8')
                                self.assertNotIn('SESSION_TOKEN', body)
                                self.assertNotIn('PLAYER_NAME_SETTING', body)
                        req = Request(
                            url + '/api/player-settings',
                            headers={'X-Dance-Token': server.session_token},
                        )
                        with urlopen(req) as response:
                            self.assertEqual(response.status, 200)
                            self.assertEqual(json.load(response), {'player_name': 'TC'})
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)


if __name__ == '__main__':
    unittest.main()

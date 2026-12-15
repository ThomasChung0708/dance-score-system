from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dance_results.database import LibraryDatabase
from dance_results.gui import create_server
from dance_results.library_service import LibraryService
from test_game_sync import GameFixture, external_line, official_line


class LazyOcrStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.db_path = self.base / 'library.sqlite3'
        with LibraryDatabase(self.db_path, []):
            pass

    def tearDown(self):
        self.temp.cleanup()

    def _get(self, server, path, *, token=True):
        headers = {'X-Dance-Token': server.session_token} if token else {}
        request = Request(f'http://127.0.0.1:{server.server_port}{path}', headers=headers)
        with urlopen(request, timeout=5) as response:
            return response.status, response.headers, response.read()

    def test_lazy_ocr_defers_monitor_and_downloads_when_ocr_unavailable(self):
        with (
            patch('dance_results.gui.ocr_available', return_value=False),
            patch('dance_results.monitor.Monitor') as monitor_cls,
            patch('dance_results.download_tracking.DownloadTracker') as download_cls,
        ):
            server = create_server(
                self.db_path,
                monitor_directory=self.base / 'monitor',
                game_sync=False,
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                monitor_cls.assert_not_called()
                download_cls.assert_not_called()
                self.assertIs(server.game.event_feed, server.automatic.event_feed)

                status, _, body = self._get(server, '/api/reviews/storage')
                self.assertEqual(status, 200)
                payload = json.loads(body)
                self.assertIs(payload['library_ready'], True)
                self.assertEqual(payload['events'], [])
                self.assertEqual(payload['mode'], 'MANUAL')

                status, _, body = self._get(server, '/api/game')
                self.assertEqual(status, 200)
                self.assertIs(json.loads(body)['ocr_available'], False)

                status, _, body = self._get(server, '/api/history')
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)['total'], 0)

                status, _, body = self._get(server, '/api/player-settings')
                self.assertEqual(status, 200)
                self.assertIn('player_name', json.loads(body))

                monitor_cls.assert_not_called()
                download_cls.assert_not_called()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)

    def test_lazy_ocr_initializes_on_demand_when_monitor_endpoint_requested(self):
        with patch('dance_results.gui.ocr_available', return_value=False):
            server = create_server(
                self.db_path,
                monitor_directory=self.base / 'monitor',
                game_sync=False,
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertFalse(server._ocr_initialized)
                status, _, body = self._get(server, '/api/monitor/status')
                self.assertEqual(status, 200)
                payload = json.loads(body)
                self.assertFalse(payload['running'])
                self.assertTrue(server._ocr_initialized)
                self.assertIsNotNone(server.monitor.downloads)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)

    def test_history_page_does_not_load_game_sync_script(self):
        server = create_server(
            self.db_path,
            monitor_directory=self.base / 'monitor',
            game_sync=False,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, _, body = self._get(server, '/history', token=False)
            self.assertEqual(status, 200)
            markup = body.decode('utf-8')
            self.assertNotIn('/game-sync.js', markup)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


class StatsServiceAndRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.fixture = GameFixture(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def test_empty_library_stats_structure(self):
        from dance_results.stats_service import personal_stats

        empty_db = self.base / 'empty.sqlite3'
        with LibraryDatabase(empty_db, []):
            pass
        service = LibraryService(empty_db)
        now = datetime(2026, 11, 17, 15, 0, tzinfo=timezone.utc)
        stats = personal_stats(service, now=now)

        self.assertEqual(stats['overall']['total_songs'], 0)
        self.assertEqual(stats['overall']['played_songs'], 0)
        self.assertEqual(stats['overall']['total_charts'], 0)
        self.assertEqual(stats['overall']['played_charts'], 0)
        self.assertEqual(stats['overall']['cleared_charts'], 0)
        self.assertIsNone(stats['overall']['clear_rate'])
        self.assertEqual(stats['overall']['total_plays'], 0)
        self.assertEqual(
            stats['overall']['lamps'],
            {'ACP': 0, 'AC': 0, 'CLEAR': 0, 'FAILED': 0, 'UNPLAYED': 0},
        )
        self.assertEqual(set(stats['by_source_type'].keys()), {'official', 'custom'})
        self.assertEqual(stats['by_level'], [])
        self.assertEqual(len(stats['recent_days']), 14)
        self.assertEqual(stats['recent_days'][0]['date'], '2026-11-04')
        self.assertEqual(stats['recent_days'][-1]['date'], '2026-11-17')
        self.assertEqual(stats['recent_14_days_total'], 0)

    def test_stats_aggregates_levels_sources_lamps_and_recent_days(self):
        from dance_results.stats_service import personal_stats

        self.fixture.append(
            official_line(
                at='2026-11-17T12:00:00Z',
                difficulty='hard',
                level=18,
                chartJudged=747,
                perfect=747,
                cool=0,
                bad=0,
                miss=0,
                maxCombo=747,
            ),
            official_line(
                at='2026-11-16T08:00:00Z',
                difficulty='easy',
                level=7,
                chartJudged=363,
                perfect=350,
                cool=10,
                bad=2,
                miss=1,
                maxCombo=200,
            ),
            external_line(
                self.fixture,
                at='2026-11-16T09:00:00Z',
            ),
            external_line(
                self.fixture,
                at='2026-10-01T09:00:00Z',
            ),
        )
        self.fixture.sync.run_once()
        service = LibraryService(self.fixture.database)
        now = datetime(2026, 11, 17, 18, 0, tzinfo=timezone.utc)
        stats = personal_stats(service, now=now)

        overall = stats['overall']
        self.assertEqual(overall['total_songs'], 4)
        self.assertEqual(overall['played_songs'], 2)
        self.assertEqual(overall['total_charts'], 7)
        self.assertEqual(overall['played_charts'], 3)
        self.assertEqual(overall['cleared_charts'], 2)
        self.assertEqual(overall['clear_rate'], 66.7)
        self.assertEqual(overall['total_plays'], 4)
        self.assertEqual(
            overall['lamps'],
            {'ACP': 1, 'AC': 0, 'CLEAR': 1, 'FAILED': 1, 'UNPLAYED': 4},
        )

        official = stats['by_source_type']['official']
        self.assertEqual(official['songs'], 1)
        self.assertEqual(official['total_charts'], 3)
        self.assertEqual(official['played_charts'], 2)
        self.assertEqual(official['cleared_charts'], 2)
        self.assertEqual(official['clear_rate'], 100.0)
        self.assertEqual(official['lamps']['ACP'], 1)
        self.assertEqual(official['lamps']['CLEAR'], 1)
        self.assertEqual(official['lamps']['UNPLAYED'], 1)

        custom = stats['by_source_type']['custom']
        self.assertEqual(custom['songs'], 3)
        self.assertEqual(custom['total_charts'], 4)
        self.assertEqual(custom['played_charts'], 1)
        self.assertEqual(custom['cleared_charts'], 0)
        self.assertEqual(custom['clear_rate'], 0.0)
        self.assertEqual(custom['lamps']['FAILED'], 1)
        self.assertEqual(custom['lamps']['UNPLAYED'], 3)

        by_level = {row['game_level']: row for row in stats['by_level']}
        self.assertEqual(by_level[18]['lamps']['ACP'], 1)
        self.assertEqual(by_level[18]['clear_rate'], 100.0)
        self.assertEqual(by_level[12]['lamps']['FAILED'], 1)
        self.assertEqual(by_level[12]['clear_rate'], 0.0)
        self.assertEqual(by_level[9]['total_charts'], 2)
        self.assertEqual(by_level[9]['lamps']['UNPLAYED'], 2)
        self.assertIsNone(by_level[9]['clear_rate'])

        days = {row['date']: row for row in stats['recent_days']}
        self.assertEqual(days['2026-11-17']['plays'], 1)
        self.assertEqual(days['2026-11-17']['cleared'], 1)
        self.assertEqual(days['2026-11-16']['plays'], 2)
        self.assertEqual(days['2026-11-16']['cleared'], 1)
        self.assertEqual(stats['recent_14_days_total'], 3)

    def test_stats_http_route_requires_token_and_returns_json(self):
        self.fixture.append(official_line())
        self.fixture.sync.run_once()
        server = create_server(
            self.fixture.database,
            monitor_directory=self.base / 'monitor',
            game_sync=False,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/api/stats'
            with self.assertRaises(HTTPError) as unauthorized:
                urlopen(url, timeout=5)
            self.assertEqual(unauthorized.exception.code, 403)
            unauthorized.exception.close()

            request = Request(url, headers={'X-Dance-Token': server.session_token})
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 200)
                payload = json.loads(response.read())
            self.assertEqual(payload['overall']['total_plays'], 1)
            self.assertEqual(payload['overall']['lamps']['AC'], 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


class ExportServiceAndRoutesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.fixture = GameFixture(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def test_csv_export_has_utf8_bom_and_neutralizes_formula_injection(self):
        from dance_results.export_service import csv_safe_cell, scores_csv

        self.assertEqual(csv_safe_cell('=CMD|"/C calc"!A0'), '\'=CMD|"/C calc"!A0')
        self.assertEqual(csv_safe_cell('+SUM(1,2)'), "'+SUM(1,2)")
        self.assertEqual(csv_safe_cell('-10'), "'-10")
        self.assertEqual(csv_safe_cell('@mention'), "'@mention")
        self.assertEqual(csv_safe_cell('  =1+1'), "'  =1+1")
        self.assertEqual(csv_safe_cell('Silly-Go-Round'), 'Silly-Go-Round')
        self.assertEqual(csv_safe_cell(1482), 1482)

        self.fixture.append(
            official_line(player='=HYPERLINK("http://evil")'),
        )
        self.fixture.sync.run_once()

        raw = scores_csv(LibraryService(self.fixture.database))
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        text = raw.decode('utf-8-sig')
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], 'Silly-Go-Round')
        self.assertEqual(rows[0]['player_name'], '\'=HYPERLINK("http://evil")')
        self.assertEqual(rows[0]['lamp_status'], 'AC')
        self.assertEqual(rows[0]['ex_score'], '1482')

    def test_json_and_sqlite_backup_http_exports_and_cleanup(self):
        self.fixture.append(official_line())
        self.fixture.sync.run_once()
        server = create_server(
            self.fixture.database,
            monitor_directory=self.base / 'monitor',
            game_sync=False,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = f'http://127.0.0.1:{server.server_port}'
            for route in (
                '/api/export/scores.csv',
                '/api/export/scores.json',
                '/api/export/backup.sqlite3',
            ):
                with self.subTest(unauth=route), self.assertRaises(HTTPError) as denied:
                    urlopen(base_url + route, timeout=5)
                self.assertEqual(denied.exception.code, 403)
                denied.exception.close()

            headers = {'X-Dance-Token': server.session_token}
            with urlopen(Request(base_url + '/api/export/scores.csv', headers=headers), timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get('Content-Type'), 'text/csv; charset=utf-8')
                self.assertIn('attachment;', resp.headers.get('Content-Disposition', ''))
                csv_data = resp.read()
            self.assertTrue(csv_data.startswith(b'\xef\xbb\xbf'))

            with urlopen(Request(base_url + '/api/export/scores.json', headers=headers), timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get('Content-Type'), 'application/json; charset=utf-8')
                self.assertIn('attachment;', resp.headers.get('Content-Disposition', ''))
                json_text = resp.read().decode('utf-8')
            self.assertIn('\n', json_text)
            exported = json.loads(json_text)
            self.assertEqual(exported['record_count'], 1)
            self.assertEqual(exported['records'][0]['title'], 'Silly-Go-Round')
            self.assertEqual(exported['records'][0]['ex_score'], 1482)

            with urlopen(Request(base_url + '/api/export/backup.sqlite3', headers=headers), timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get('Content-Type'), 'application/vnd.sqlite3')
                self.assertIn('attachment;', resp.headers.get('Content-Disposition', ''))
                backup_bytes = resp.read()

            downloaded = self.base / 'downloaded-backup.sqlite3'
            downloaded.write_bytes(backup_bytes)
            with closing(sqlite3.connect(self.fixture.database)) as live_db:
                live_version = live_db.execute('PRAGMA user_version').fetchone()[0]
                live_count = live_db.execute('SELECT COUNT(*) FROM play_records').fetchone()[0]
            with closing(sqlite3.connect(downloaded)) as copy_db:
                self.assertEqual([r[0] for r in copy_db.execute('PRAGMA quick_check')], ['ok'])
                self.assertEqual(copy_db.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(copy_db.execute('PRAGMA user_version').fetchone()[0], live_version)
                self.assertEqual(copy_db.execute('SELECT COUNT(*) FROM play_records').fetchone()[0], live_count)

            backups_dir = self.fixture.database.parent / 'backups'
            leftover = list(backups_dir.glob('*.export.*.sqlite3')) if backups_dir.exists() else []
            self.assertEqual(leftover, [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    def test_verified_backup_captures_uncheckpointed_wal_commits(self):
        from dance_results.export_service import verified_backup_file

        wal_db = self.base / 'wal_library.sqlite3'
        with LibraryDatabase(wal_db, []) as lib:
            lib.connection.execute('PRAGMA journal_mode=WAL')
            lib.connection.execute('PRAGMA wal_autocheckpoint=0')
            lib.connection.execute(
                "INSERT INTO library_roots(path,path_key,created_at,root_kind) "
                "VALUES('WALRoot','walroot','2026-11-17T00:00:00Z','filesystem')"
            )
            lib.connection.commit()
            wal_sidecar = Path(str(wal_db) + '-wal')
            self.assertTrue(wal_sidecar.exists())
            self.assertGreater(wal_sidecar.stat().st_size, 0)
            with verified_backup_file(LibraryService(wal_db)) as backup_path:
                with closing(sqlite3.connect(backup_path)) as copy_db:
                    roots = [r[0] for r in copy_db.execute('SELECT path FROM library_roots')]
                    self.assertEqual(roots, ['WALRoot'])
                    self.assertEqual([r[0] for r in copy_db.execute('PRAGMA quick_check')], ['ok'])


class RejectedRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.fixture = GameFixture(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def test_retry_rejected_imports_fixed_moves_unresolved_and_keeps_broken(self):
        results_file = self.fixture.character / 'results.jsonl'
        bad_fixed = official_line(at='2026-11-17T12:00:00Z', perfect=700, cool=12)
        bad_unresolved = official_line(
            at='2026-11-17T12:05:00Z',
            song={
                'kind': 'official',
                'title': 'Missing Song',
                'artist': 'Unknown',
                'gn': 'missing999.gn',
                'fileId': 99999,
            },
            difficulty='invalid',
            perfect=700,
            cool=12,
        )
        bad_permanent = '{not-json'
        self.fixture.append(bad_fixed, bad_unresolved, bad_permanent)

        status = self.fixture.sync.run_once()
        self.assertEqual(len(status['rejected']), 3)
        self.assertEqual(len(self.fixture.records()), 0)

        fixed_line_1 = json.dumps(
            official_line(at='2026-11-17T12:00:00Z', perfect=735, cool=12),
            ensure_ascii=False,
        ).encode('utf-8')
        fixed_line_2 = json.dumps(
            official_line(
                at='2026-11-17T12:05:00Z',
                song={
                    'kind': 'official',
                    'title': 'Missing Song',
                    'artist': 'Unknown',
                    'gn': 'missing999.gn',
                    'fileId': 99999,
                },
                perfect=735,
                cool=12,
            ),
            ensure_ascii=False,
        ).encode('utf-8')
        broken_line_3 = b'{still-broken'
        content = fixed_line_1 + b'\n' + fixed_line_2 + b'\n' + broken_line_3 + b'\n'
        results_file.write_bytes(content)

        state = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        offsets = [
            0,
            len(fixed_line_1) + 1,
            len(fixed_line_1) + 1 + len(fixed_line_2) + 1,
        ]
        state['rejected'] = [
            {'file': str(results_file), 'offset': offset, 'reason': 'prior failure'}
            for offset in offsets
        ]
        self.fixture.sync.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

        outcome = self.fixture.sync.retry_rejected()
        self.assertEqual(
            outcome,
            {'attempted': 3, 'imported': 1, 'unresolved': 1, 'still_rejected': 1},
        )
        self.assertEqual(len(self.fixture.records()), 1)
        self.assertEqual(len(self.fixture.sync.event_feed.snapshot()), 1)

        after_status = self.fixture.sync.status()
        self.assertEqual(len(after_status['rejected']), 1)
        self.assertEqual(after_status['rejected'][0]['offset'], offsets[2])
        self.assertEqual(len(after_status['pending']), 1)

        saved_state = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        self.assertEqual(len(saved_state['rejected']), 1)
        self.assertEqual(saved_state['rejected'][0]['offset'], offsets[2])

    def test_retry_rejected_refuses_file_outside_profile_directory(self):
        outside = self.base / 'outside.jsonl'
        outside.write_text(
            json.dumps(official_line(), ensure_ascii=False) + '\n',
            encoding='utf-8',
        )
        self.fixture.sync.run_once()
        state = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        state['rejected'] = [{'file': str(outside), 'offset': 0, 'reason': 'tampered'}]
        self.fixture.sync.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

        outcome = self.fixture.sync.retry_rejected()
        self.assertEqual(
            outcome,
            {'attempted': 1, 'imported': 0, 'unresolved': 0, 'still_rejected': 1},
        )
        self.assertEqual(len(self.fixture.records()), 0)

    def test_retry_rejected_http_endpoint_requires_token_and_returns_counts(self):
        self.fixture.append('{broken')
        self.fixture.sync.run_once()
        server = create_server(
            self.fixture.database,
            monitor_directory=self.base / 'monitor',
            game_sync=False,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/api/game/retry-rejected'
            unauth = Request(
                url,
                data=b'{}',
                headers={'Content-Type': 'application/json'},
            )
            with self.assertRaises(HTTPError) as denied:
                urlopen(unauth, timeout=5)
            self.assertEqual(denied.exception.code, 403)
            denied.exception.close()

            results_file = self.fixture.character / 'results.jsonl'
            results_file.write_bytes(
                json.dumps(official_line(), ensure_ascii=False).encode('utf-8') + b'\n'
            )

            auth = Request(
                url,
                data=b'{}',
                headers={
                    'Content-Type': 'application/json',
                    'X-Dance-Token': server.session_token,
                },
            )
            with urlopen(auth, timeout=5) as response:
                self.assertEqual(response.status, 200)
                payload = json.loads(response.read())
            self.assertEqual(payload['attempted'], 1)
            self.assertEqual(payload['imported'], 1)
            self.assertEqual(payload['unresolved'], 0)
            self.assertEqual(payload['still_rejected'], 0)
            self.assertEqual(payload['status']['rejected'], [])
            self.assertEqual(len(self.fixture.records()), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)


if __name__ == '__main__':
    unittest.main()

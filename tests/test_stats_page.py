"""Stats page: today/session summaries, play-day boundary, targets and the Edge DOM."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from dance_results.gui import create_server
from dance_results.library_service import LibraryService
from dance_results.stats_service import personal_stats
from test_game_sync import GameFixture, official_line
from tests._dom_runtime import require_dom_runtime

JST = timezone(timedelta(hours=9))


def at(moment):
    return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def plays(start):
    """Five plays relative to a UTC start: two sessions, one new clear, one EX gain."""
    hour = timedelta(hours=1)
    minute = timedelta(minutes=1)
    return [
        # Previous play day: hard CLEAR with 3 BAD+MISS, easy far from AC.
        official_line(at=at(start - 26 * hour), perfect=700, cool=44, bad=2, miss=1, maxCombo=400),
        official_line(at=at(start - 42 * hour), difficulty='easy', level=7, chartJudged=363,
                      perfect=300, cool=40, bad=3, miss=20, maxCombo=100),
        # Today, session 1: hard becomes AC (7 COOL) then 3 COOL: EX 1444 -> 1491.
        official_line(at=at(start), perfect=740, cool=7),
        official_line(at=at(start + 25 * minute), perfect=744, cool=3),
        # Today, session 2 (45 min break): first normal CLEAR, 2 BAD+MISS.
        official_line(at=at(start + 70 * minute), difficulty='normal', level=12, chartJudged=436,
                      perfect=400, cool=34, bad=1, miss=1, maxCombo=300),
    ]


class StatsSummaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = GameFixture(Path(temporary.name).resolve())
        # 23:00 JST; the last play is 00:10 JST next calendar day, still the same play day.
        self.start = datetime(2026, 11, 17, 14, 0, tzinfo=timezone.utc)
        self.fixture.append(*plays(self.start))
        self.fixture.sync.run_once()
        self.service = LibraryService(self.fixture.database)

    def stats(self, tz=JST, now=datetime(2026, 11, 17, 19, 0, tzinfo=timezone.utc)):
        return personal_stats(self.service, now=now, tz=tz)

    def test_today_counts_new_lamps_and_best_gains(self):
        today = self.stats()['today']
        self.assertEqual(today['plays'], 3)
        self.assertEqual(
            [(item['difficulty'], item['from_lamp'], item['lamp']) for item in today['new_lamps']],
            [('HARD', 'CLEAR', 'AC'), ('NORMAL', 'UNPLAYED', 'CLEAR')],
        )
        self.assertEqual(today['new_lamp_count'], 2)
        self.assertEqual(
            [(item['from_ex'], item['ex_score'], item['gain']) for item in today['improvements']],
            [(1444, 1491, 47)],
        )
        self.assertEqual(today['new_lamps'][0]['title'], 'Silly-Go-Round')
        self.assertIsInstance(today['new_lamps'][0]['song_id'], int)

    def test_sessions_split_on_30_minute_breaks_newest_first(self):
        sessions = self.stats()['sessions']
        self.assertEqual([session['plays'] for session in sessions], [1, 2, 1, 1])
        self.assertEqual(sessions[1]['new_lamp_count'], 1)
        self.assertEqual(sessions[1]['improvements'][0]['gain'], 47)
        self.assertEqual(sessions[0]['new_lamps'][0]['lamp'], 'CLEAR')
        self.assertEqual(sessions[1]['start'], '2026-11-17T23:00:00+09:00')

    def test_play_day_uses_local_zone_and_starts_at_five(self):
        jst_days = {day['date']: day['plays'] for day in self.stats()['recent_days']}
        # 00:10 JST on 11/18 belongs to the 11/17 play day; nothing lands on 11/18.
        self.assertEqual(jst_days['2026-11-17'], 3)
        self.assertNotIn('2026-11-18', jst_days)
        # 05:00 JST 11/16 (20:00Z 11/15) is the 11/16 play day in JST, 11/15 in UTC.
        self.assertEqual(jst_days['2026-11-16'], 2)
        utc_days = {day['date']: day['plays'] for day in self.stats(tz=timezone.utc)['recent_days']}
        self.assertEqual(utc_days['2026-11-15'], 1)
        self.assertEqual(utc_days['2026-11-16'], 1)
        # 04:59 JST on 11/18 is still the 11/17 play day; 05:00 starts 11/18 with no plays yet.
        still = self.stats(now=datetime(2026, 11, 17, 19, 59, tzinfo=timezone.utc))
        self.assertEqual(still['today']['plays'], 3)
        fresh = self.stats(now=datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(fresh['today']['plays'], 0)
        self.assertEqual(fresh['today']['new_lamps'], [])

    def test_targets_use_least_mistakes_within_five(self):
        targets = self.stats()['targets']
        self.assertEqual(targets['near_ac']['limit'], 5)
        # normal CLEAR with 2 BAD+MISS is close; easy with 23 is not.
        self.assertEqual(
            [(item['difficulty'], item['gap']) for item in targets['near_ac']['charts']],
            [('NORMAL', 2)],
        )
        self.assertEqual(targets['near_ac']['count'], 1)
        self.assertEqual(
            [(item['difficulty'], item['lamp'], item['gap']) for item in targets['near_acp']['charts']],
            [('HARD', 'AC', 3)],
        )

    def test_empty_library_has_empty_summaries(self):
        empty = self.fixture.database.parent / 'empty.sqlite3'
        from dance_results.database import LibraryDatabase
        with LibraryDatabase(empty, []):
            pass
        stats = personal_stats(LibraryService(empty), tz=JST)
        self.assertEqual(stats['today']['plays'], 0)
        self.assertEqual(stats['sessions'], [])
        self.assertEqual(stats['targets']['near_ac']['charts'], [])
        self.assertEqual(stats['targets']['near_acp']['count'], 0)


class StatsPageDomTests(unittest.TestCase):
    def test_stats_page_in_edge(self):
        node, playwright = require_dom_runtime(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        fixture = GameFixture(base)
        # The server uses this computer's zone: anchor plays one hour into today's play day.
        local_now = datetime.now().astimezone()
        day_start = (local_now - timedelta(hours=5)).replace(hour=5, minute=0, second=0, microsecond=0)
        fixture.append(*plays(day_start + timedelta(hours=1)))
        fixture.sync.run_once()
        server = create_server(fixture.database, monitor_directory=base / 'monitor', game_sync=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            server.shutdown()
            server.server_close()
            thread.join(3)

        self.addCleanup(cleanup)
        result = subprocess.run(
            [node, str(Path(__file__).with_name('stats_dom.cjs')), str(playwright),
             f'http://127.0.0.1:{server.server_port}', str(base)],
            capture_output=True, text=True, encoding='utf8', timeout=90,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()

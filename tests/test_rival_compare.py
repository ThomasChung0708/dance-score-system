"""Phase 2: Serverless friend rival score comparison tests."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dance_results.export_service import CSV_COLUMNS, export_records, scores_csv, scores_json
from dance_results.gui import create_server
from dance_results.library_service import LibraryService
from dance_results.rival_service import rival_catalog
from test_game_sync import GameFixture, external_line, k_row, official_line
from tests._dom_runtime import require_dom_runtime

RIVAL_JS = Path(__file__).resolve().parents[1] / 'dance_results' / 'gui_assets' / 'rival.js'


def custom_line(fixture, **changes):
    line = external_line(fixture)
    line.update(changes)
    return line


class ExportEnrichmentAndCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.fixture = GameFixture(self.base)

    def test_export_includes_official_gn_and_external_pack_id_and_keeps_csv_columns(self):
        self.fixture.append(
            official_line(at='2026-11-17T12:00:00Z'),
            custom_line(self.fixture, at='2026-11-17T12:05:00Z', failed=False, perfect=600, cool=30, bad=5, miss=5, maxCombo=300),
        )
        self.fixture.sync.run_once()
        service = LibraryService(self.fixture.database)

        records = export_records(service)
        self.assertEqual(len(records), 2)
        by_source = {rec['source_type']: rec for rec in records}
        self.assertEqual(by_source['official']['official_gn'], 'sdom5023k.gn')
        self.assertEqual(by_source['official']['external_pack_id'], '')
        self.assertEqual(by_source['custom']['official_gn'], '')
        self.assertEqual(by_source['custom']['external_pack_id'], 'sha256:abc')

        exported_json = json.loads(scores_json(service).decode('utf-8'))
        self.assertEqual(exported_json['record_count'], 2)
        self.assertEqual(
            {rec['source_type']: (rec['official_gn'], rec['external_pack_id']) for rec in exported_json['records']},
            {
                'official': ('sdom5023k.gn', ''),
                'custom': ('', 'sha256:abc'),
            },
        )

        # CSV columns stay backward-compatible.
        self.assertNotIn('official_gn', CSV_COLUMNS)
        self.assertNotIn('external_pack_id', CSV_COLUMNS)
        csv_rows = list(csv.DictReader(io.StringIO(scores_csv(service).decode('utf-8-sig'))))
        self.assertEqual(tuple(csv_rows[0].keys()), CSV_COLUMNS)

    def test_export_falls_back_to_evidence_pack_id_when_song_payload_lacks_game_cache(self):
        self.fixture.append(
            custom_line(self.fixture, at='2026-11-17T12:05:00Z', failed=False, perfect=600, cool=30, bad=5, miss=5, maxCombo=300),
        )
        self.fixture.sync.run_once()
        # Simulate an older SONG-scanner custom song whose payload_json has no game_cache.
        conn = sqlite3.connect(self.fixture.database)
        try:
            conn.execute("UPDATE songs SET payload_json = '{}' WHERE source_type = 'custom'")
            conn.commit()
        finally:
            conn.close()

        service = LibraryService(self.fixture.database)
        records = export_records(service)
        self.assertEqual(records[0]['external_pack_id'], 'sha256:abc')
        catalog = rival_catalog(service)
        custom_hard = next(
            c for c in catalog['charts']
            if c['source_type'] == 'custom' and c['title'] == '外部曲' and c['difficulty'] == 'HARD'
        )
        self.assertEqual(custom_hard['external_pack_id'], 'sha256:abc')

    def test_rival_catalog_route_token_protection_and_best_rules(self):
        # Official HARD played (COMPLETED AC), Official EASY unplayed, Custom HARD FAILED only.
        self.fixture.append(
            official_line(at='2026-11-17T12:00:00Z', difficulty='hard', perfect=735, cool=12),
            custom_line(self.fixture, at='2026-11-17T12:05:00Z', failed=True, perfect=400, cool=20, bad=10, miss=10, maxCombo=200),
        )
        self.fixture.sync.run_once()

        server = create_server(
            self.fixture.database,
            monitor_directory=self.base / 'monitor',
            game_sync=False,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(3)))

        url = f'http://127.0.0.1:{server.server_port}/api/rival/catalog'
        with self.assertRaises(HTTPError) as denied:
            urlopen(url, timeout=5)
        self.assertEqual(denied.exception.code, 403)
        denied.exception.close()

        request = Request(url, headers={'X-Dance-Token': server.session_token})
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            payload = json.loads(response.read())

        self.assertEqual(payload['chart_count'], len(payload['charts']))
        self.assertGreaterEqual(payload['chart_count'], 7)

        by_key = {(c['title'], c['difficulty']): c for c in payload['charts']}
        off_hard = by_key[('Silly-Go-Round', 'HARD')]
        self.assertEqual(off_hard['official_gn'], 'sdom5023k.gn')
        self.assertEqual(off_hard['best_lamp'], 'AC')
        self.assertEqual(off_hard['best_ex_score'], 1482)
        self.assertEqual(off_hard['total_notes'], 747)
        self.assertFalse(off_hard['comparison_paused'])

        off_easy = by_key[('Silly-Go-Round', 'EASY')]
        self.assertEqual(off_easy['best_lamp'], 'UNPLAYED')
        self.assertIsNone(off_easy['best_ex_score'])
        self.assertEqual(off_easy['total_notes'], 363)

        # FAILED play must never set best_ex_score for rival EX comparison.
        ext_hard = by_key[('外部曲', 'HARD')]
        self.assertEqual(ext_hard['external_pack_id'], 'sha256:abc')
        self.assertEqual(ext_hard['best_lamp'], 'FAILED')
        self.assertIsNone(ext_hard['best_ex_score'])

    def test_rival_catalog_pauses_ex_on_conflicting_total_notes(self):
        # Play 1 with 640 notes, Play 2 on same chart with 650 notes -> comparison conflict.
        self.fixture.append(
            custom_line(self.fixture, at='2026-11-17T12:00:00Z', failed=False, chartJudged=640, perfect=600, cool=30, bad=5, miss=5, maxCombo=300),
            custom_line(self.fixture, at='2026-11-17T12:05:00Z', failed=False, chartJudged=650, perfect=620, cool=20, bad=5, miss=5, maxCombo=300),
        )
        self.fixture.sync.run_once()
        catalog = rival_catalog(LibraryService(self.fixture.database))
        ext_hard = next(c for c in catalog['charts'] if c['title'] == '外部曲' and c['difficulty'] == 'HARD')
        self.assertTrue(ext_hard['comparison_paused'])
        self.assertIsNone(ext_hard['best_ex_score'])
        self.assertEqual(ext_hard['best_lamp'], 'CLEAR')


class RivalMatcherNodeTests(unittest.TestCase):
    def _run_node(self, script: str) -> dict:
        proc = subprocess.run(
            ['node', '-e', script, str(RIVAL_JS)],
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def test_matching_tiers_and_strict_total_notes_guard(self):
        script = r"""
const rival = require(process.argv[1]);
const catalog = [
  {song_id: 1, title: 'Official A', artist: 'Art', source_type: 'official', official_gn: 'sdom0001k.gn', external_pack_id: '', pack_name: '', relative_folder: 'K/1/sdom0001k.gn', difficulty: 'HARD', game_level: 18, total_notes: 700, best_lamp: 'AC', best_ex_score: 1380, comparison_paused: false},
  {song_id: 2, title: 'Official NullNotes', artist: 'Art', source_type: 'official', official_gn: 'sdom0002k.gn', external_pack_id: '', pack_name: '', relative_folder: 'K/2/sdom0002k.gn', difficulty: 'NORMAL', game_level: 10, total_notes: null, best_lamp: 'UNPLAYED', best_ex_score: null, comparison_paused: false},
  {song_id: 3, title: 'Custom Moved', artist: 'Maker', source_type: 'custom', official_gn: '', external_pack_id: 'sha256:moved1', pack_name: 'PackA', relative_folder: 'PackA/FolderA', difficulty: 'HARD', game_level: 15, total_notes: 800, best_lamp: 'CLEAR', best_ex_score: 1500, comparison_paused: false},
  {song_id: 4, title: 'Custom Legacy', artist: 'Maker2', source_type: 'custom', official_gn: '', external_pack_id: '', pack_name: 'PackB', relative_folder: 'PackB/SongB', difficulty: 'HARD', game_level: 14, total_notes: 650, best_lamp: 'CLEAR', best_ex_score: 1200, comparison_paused: false},
  {song_id: 5, title: 'Same Title Custom', artist: 'Artist X', source_type: 'custom', official_gn: '', external_pack_id: '', pack_name: 'PackC', relative_folder: 'PackC/Chart500', difficulty: 'HARD', game_level: 11, total_notes: 500, best_lamp: 'CLEAR', best_ex_score: 950, comparison_paused: false},
  {song_id: 6, title: 'Same Title Custom', artist: 'Artist X', source_type: 'custom', official_gn: '', external_pack_id: '', pack_name: 'PackD', relative_folder: 'PackD/Chart900', difficulty: 'HARD', game_level: 16, total_notes: 900, best_lamp: 'AC', best_ex_score: 1780, comparison_paused: false},
  {song_id: 7, title: 'Dup Exact', artist: 'Artist Y', source_type: 'custom', official_gn: '', external_pack_id: '', pack_name: 'PackE', relative_folder: 'PackE/One', difficulty: 'HARD', game_level: 12, total_notes: 600, best_lamp: 'CLEAR', best_ex_score: 1100, comparison_paused: false},
  {song_id: 8, title: 'Dup Exact', artist: 'Artist Y', source_type: 'custom', official_gn: '', external_pack_id: '', pack_name: 'PackF', relative_folder: 'PackF/Two', difficulty: 'HARD', game_level: 12, total_notes: 600, best_lamp: 'CLEAR', best_ex_score: 1120, comparison_paused: false},
  {song_id: 9, title: 'No Artist Custom', artist: '', source_type: 'custom', official_gn: '', external_pack_id: '', pack_name: 'PackG', relative_folder: 'PackG/NoArt', difficulty: 'EASY', game_level: 5, total_notes: 320, best_lamp: 'UNPLAYED', best_ex_score: null, comparison_paused: false},
];

const friendPayload = {
  records: [
    // Tier 1 official match
    {song_id: 101, title: 'Renamed Local', source_type: 'official', official_gn: 'sdom0001k.gn', difficulty: 'HARD', game_level: 18, total_notes: 700, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 1350, player_name: 'RivalA'},
    // Tier 3 legacy official match (no official_gn, catalog has null total_notes)
    {song_id: 102, title: 'Official NullNotes', source_type: 'official', difficulty: 'NORMAL', game_level: 10, total_notes: 400, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 760, player_name: 'RivalA'},
    // Tier 2a custom match across moved folder via external_pack_id
    {song_id: 103, title: 'Custom Moved', artist: 'Maker', source_type: 'custom', external_pack_id: 'sha256:moved1', pack_name: 'OtherPack', relative_folder: 'OtherPack/DifferentDir', difficulty: 'HARD', game_level: 15, total_notes: 800, completion_status: 'COMPLETED', lamp_status: 'AC', ex_score: 1550, player_name: 'RivalA'},
    // Tier 2b legacy custom match via pack_name + relative_folder + total_notes
    {song_id: 104, title: 'Custom Legacy', artist: 'Maker2', source_type: 'custom', pack_name: 'PackB', relative_folder: 'PackB\\SongB', difficulty: 'HARD', game_level: 14, total_notes: 650, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 1200, player_name: 'RivalA'},
    // Tier 3 custom fallback picks ONLY the 500-note chart, never the 900-note chart
    {song_id: 105, title: 'Same Title Custom', artist: 'Artist X', source_type: 'custom', pack_name: 'Else', relative_folder: 'Else/Moved', difficulty: 'HARD', game_level: 11, total_notes: 500, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 960, player_name: 'RivalA'},
    // Same-title custom chart with DIFFERENT total_notes (777) must NOT falsely match 500 or 900!
    {song_id: 106, title: 'Same Title Custom', artist: 'Artist X', source_type: 'custom', pack_name: 'Else2', relative_folder: 'Else2/Moved', difficulty: 'HARD', game_level: 13, total_notes: 777, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 1400, player_name: 'RivalA'},
    // Duplicate exact custom chart (same title, artist, diff, total_notes=600) must be ambiguous!
    {song_id: 107, title: 'Dup Exact', artist: 'Artist Y', source_type: 'custom', pack_name: 'Else3', relative_folder: 'Else3/Moved', difficulty: 'HARD', game_level: 12, total_notes: 600, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 1110, player_name: 'RivalA'},
    // Tier 3 custom fallback with empty artist
    {song_id: 108, title: 'No Artist Custom', artist: '', source_type: 'custom', pack_name: 'Else4', relative_folder: 'Else4/Moved', difficulty: 'EASY', game_level: 5, total_notes: 320, completion_status: 'COMPLETED', lamp_status: 'ACP', ex_score: 640, player_name: 'RivalA'},
    // Official Tier 1 with mismatched total_notes -> notes_mismatch
    {song_id: 109, title: 'Official A', source_type: 'official', official_gn: 'sdom0001k.gn', difficulty: 'EASY', game_level: 7, total_notes: 350, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 600, player_name: 'RivalA'},
  ],
};

const parsed = rival.parseFriendPayload(friendPayload);
const res = rival.compareWithCatalog(catalog, parsed);
console.log(JSON.stringify({
  friendName: res.friendName,
  matched: res.matched.map(r => ({song_id: r.song_id, tier: r.tier, exDiff: r.exDiff, exOutcome: r.exOutcome, lampOutcome: r.lampOutcome, unplayedLocal: r.unplayedLocal})),
  unmatched: res.unmatched.map(u => ({title: u.friend.title, notes: u.friend.total_notes, reason: u.reason})),
  summary: res.summary,
}));
"""
        out = self._run_node(script)
        self.assertEqual(out['friendName'], 'RivalA')
        matched_by_id = {m['song_id']: m for m in out['matched']}
        self.assertEqual(set(matched_by_id.keys()), {1, 2, 3, 4, 5, 9})
        self.assertEqual(matched_by_id[1]['tier'], 1)
        self.assertEqual(matched_by_id[1]['exDiff'], 30)
        self.assertEqual(matched_by_id[2]['tier'], 3)
        self.assertTrue(matched_by_id[2]['unplayedLocal'])
        self.assertEqual(matched_by_id[3]['tier'], 2)
        self.assertEqual(matched_by_id[3]['exDiff'], -50)
        self.assertEqual(matched_by_id[4]['tier'], 2)
        self.assertEqual(matched_by_id[4]['exDiff'], 0)
        self.assertEqual(matched_by_id[5]['tier'], 3)
        self.assertEqual(matched_by_id[5]['exDiff'], -10)
        self.assertEqual(matched_by_id[9]['tier'], 3)
        self.assertTrue(matched_by_id[9]['unplayedLocal'])

        unmatched = {(u['title'], u['notes']): u['reason'] for u in out['unmatched']}
        self.assertEqual(unmatched[('Same Title Custom', 777)], 'notes_mismatch')
        self.assertEqual(unmatched[('Dup Exact', 600)], 'ambiguous')
        self.assertEqual(unmatched[('Official A', 350)], 'missing')

    def test_friend_reduction_guards_and_caps(self):
        script = r"""
const rival = require(process.argv[1]);
const payload = {
  records: [
    // FAILED play with high ex_score must NOT set best_ex_score
    {song_id: 1, title: 'Song1', source_type: 'official', official_gn: 'g1.gn', difficulty: 'HARD', total_notes: 500, completion_status: 'FAILED', lamp_status: 'FAILED', ex_score: 999, player_name: 'Alice'},
    // Unverified record (empty lamp_status) must NOT set best_ex_score
    {song_id: 1, title: 'Song1', source_type: 'official', official_gn: 'g1.gn', difficulty: 'HARD', total_notes: 500, completion_status: 'COMPLETED', lamp_status: '', ex_score: 995, player_name: 'Alice'},
    // Valid completed record sets best_ex_score and best_lamp
    {song_id: 1, title: 'Song1', source_type: 'official', official_gn: 'g1.gn', difficulty: 'HARD', total_notes: 500, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 900, perfect: 440, cool: 20, bad: 10, miss: 30, player_name: 'Bob'},
    // Bad arithmetic play must be ignored for EX
    {song_id: 1, title: 'Song1', source_type: 'official', official_gn: 'g1.gn', difficulty: 'HARD', total_notes: 500, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 999, perfect: 440, cool: 20, bad: 10, miss: 30, player_name: 'Alice'},
    // Conflicting total_notes across two COMPLETED plays -> comparison_paused
    {song_id: 2, title: 'ConflictSong', source_type: 'official', official_gn: 'g2.gn', difficulty: 'HARD', total_notes: 600, completion_status: 'COMPLETED', lamp_status: 'CLEAR', ex_score: 1100, player_name: 'Alice'},
    {song_id: 2, title: 'ConflictSong', source_type: 'official', official_gn: 'g2.gn', difficulty: 'HARD', total_notes: 620, completion_status: 'COMPLETED', lamp_status: 'AC', ex_score: 1200, player_name: 'Alice'},
  ],
};
const parsed = rival.parseFriendPayload(payload);
let overCapErr = '';
try {
  rival.parseFriendPayload({records: new Array(100001).fill({})});
} catch (e) {
  overCapErr = e.message;
}
console.log(JSON.stringify({
  friendName: parsed.friendName,
  charts: parsed.charts,
  overCapErr,
}));
"""
        out = self._run_node(script)
        self.assertEqual(out['friendName'], 'Alice')
        by_title = {c['title']: c for c in out['charts']}
        self.assertEqual(by_title['Song1']['best_lamp'], 'CLEAR')
        self.assertEqual(by_title['Song1']['best_ex_score'], 900)
        self.assertFalse(by_title['Song1']['comparison_paused'])
        self.assertEqual(by_title['ConflictSong']['best_lamp'], 'AC')
        self.assertIsNone(by_title['ConflictSong']['best_ex_score'])
        self.assertTrue(by_title['ConflictSong']['comparison_paused'])
        self.assertIn('100,000', out['overCapErr'])


class RivalDomTests(unittest.TestCase):
    def test_rival_compare_flow_in_edge(self):
        node, playwright = require_dom_runtime(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        fixture = GameFixture(base)
        fixture.write_cache([
            (0, '\\Pack\\Song', 'Pack', [
                {'key': '', 'title': '外部曲', 'artist': '作者', 'pack_id': 'sha256:abc', 'charts': [(0, 3, 200), (2, 12, 640)]},
            ]),
            (0, '\\PackA\\Dup1', 'PackA', [
                {'key': '', 'title': '同名曲', 'artist': '同作者', 'pack_id': 'sha256:dup1', 'charts': [(2, 14, 500)]},
            ]),
            (0, '\\PackB\\Dup2', 'PackB', [
                {'key': '', 'title': '同名曲', 'artist': '同作者', 'pack_id': 'sha256:dup2', 'charts': [(2, 14, 500)]},
            ]),
        ])
        fixture.write_csv([k_row()])
        fixture.append(
            # Official HARD: AC, EX 1482
            official_line(at='2026-11-17T12:00:00Z', difficulty='hard', level=18, chartJudged=747, perfect=735, cool=12, bad=0, miss=0, maxCombo=747),
            # Official NORMAL: CLEAR, EX 830
            official_line(at='2026-11-17T12:05:00Z', difficulty='normal', level=9, chartJudged=436, perfect=400, cool=30, bad=4, miss=2, maxCombo=200),
            # Custom HARD: CLEAR, EX 1210
            custom_line(fixture, at='2026-11-17T12:10:00Z', failed=False, perfect=590, cool=30, bad=10, miss=10, maxCombo=300),
        )
        fixture.sync.run_once()

        server = create_server(fixture.database, monitor_directory=base / 'monitor', game_sync=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(3)))

        result = subprocess.run(
            [
                node,
                str(Path(__file__).with_name('rival_dom.cjs')),
                str(playwright),
                f'http://127.0.0.1:{server.server_port}',
                str(base),
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            timeout=90,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()

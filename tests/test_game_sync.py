"""Game folder mode: song lists and results read straight from the game, no OCR."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from dance_results import app_paths, game_sync, song_cache
from dance_results.database import LibraryDatabase
from dance_results.game_folder import GameFolderError, character_results, resolve
from dance_results.game_sync import (
    GameSync,
    ResultLineError,
    _split_root,
    _write_json,
    line_identity,
    parse_line,
    song_folder_key,
    sync_external,
)
from dance_results.official_import import REQUIRED


# ---------------------------------------------------------------- fixtures


def _s(text: str) -> bytes:
    data = text.encode('utf-8')
    length, out = len(data), bytearray()
    while True:
        byte = length & 0x7F
        length >>= 7
        out.append(byte | (0x80 if length else 0))
        if not length:
            break
    return bytes(out) + data


def _path(value: str, relative: bool = True) -> bytes:
    return bytes([1 if relative else 0]) + _s(value)


def cache_bytes(roots, folders, version=35) -> bytes:
    """Same layout as ExternalScanCache.Write in the game (v35/v36/v37)."""
    out = bytearray(struct.pack('<Ii', 0x53444F43, version))
    out += _s('parse') + _s('diff') + struct.pack('<i', len(roots))
    for root in roots:
        out += _s(root)
    out += struct.pack('<i', len(folders))
    for root_index, relative, group, songs in folders:
        out += struct.pack('<i', root_index) + _s(relative) + _s('sig') + _s(group) + struct.pack('<i', len(songs))
        for song in songs:
            out += _s(song['key']) + _s(song['title']) + _s(song['title']) + _s(song['artist']) + _s('')
            for _ in range(7):
                out += _path('')
            out += _s(song['pack_id']) + struct.pack('<dd', 150.0, 150.0)
            out += struct.pack('<iiiii', song.get('format', 2), 0, 0, 90, 0) + struct.pack('<q', 0)
            out += struct.pack('<i', len(song['charts']))
            for slot, level, notes in song['charts']:
                out += struct.pack('<i', slot) + _path('\\song.sm') + struct.pack('<iiii', slot, notes, level, 90)
                out += struct.pack('<f', 1.0) + struct.pack('<d', 1.0) + struct.pack('<f', 1.0)
                out += struct.pack('<ddd', 0, 0, 0) + struct.pack('<ii', notes, notes) + _s('')
    return bytes(out)


def csv_bytes(rows) -> bytes:
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=[*REQUIRED, 'hidden'])
    writer.writeheader()
    writer.writerows(rows)
    return b'\xef\xbb\xbf' + stream.getvalue().encode('utf-8')


def k_row(**changes):
    return {
        'fileId': '15023', 'title': 'Silly-Go-Round', 'artist': 'Yuuka', 'bpm': '163', 'mode': 'K', 'gn': 'sdom5023k.gn',
        'lvEasy': '7', 'notesEasy': '363', 'lvNormal': '9', 'notesNormal': '436', 'lvHard': '18', 'notesHard': '747',
        'hidden': '', **changes,
    }


def official_line(**changes):
    line = {
        'v': 1, 'at': '2026-11-17T12:42:16Z', 'player': 'Eithwa',
        'song': {'kind': 'official', 'title': 'Silly-Go-Round', 'artist': 'Yuuka', 'gn': 'sdom5023k.gn', 'fileId': 15023},
        'difficulty': 'hard', 'level': 18, 'chartJudged': 747,
        'perfect': 735, 'cool': 12, 'bad': 0, 'miss': 0, 'maxCombo': 747, 'score': 52703,
        'accuracy': 100, 'grade': 'A++', 'failed': False, 'online': True, 'host': False, 'mode': 1, 'players': 2,
    }
    line.update(changes)
    return line


class GameFixture:
    """A fake installation: dance.exe, song_table.csv, DATA via data_root.txt, one character."""

    def __init__(self, base: Path):
        self.base = base
        self.game = base / 'game'
        self.data = base / 'elsewhere' / 'DATA'
        self.songs_root = base / 'Songs'
        (self.game / 'dance_Data' / 'StreamingAssets').mkdir(parents=True)
        (self.game / 'dance.exe').write_bytes(b'')
        (self.game / 'data_root.txt').write_text(str(self.data) + '\n', encoding='utf-8')
        (self.data / 'CACHE').mkdir(parents=True)
        self.character = self.data / 'PROFILE' / 'accounts' / 'acc' / '656974687761'
        self.character.mkdir(parents=True)
        (self.character / 'profile.json').write_text(json.dumps({'name': 'Eithwa'}), encoding='utf-8')
        self.write_csv([k_row()])
        self.external = self.songs_root / 'Pack' / 'Song'
        self.write_cache([
            (0, '\\Pack\\Song', 'Pack', [
                {'key': '', 'title': '外部曲', 'artist': '作者', 'pack_id': 'sha256:abc', 'charts': [(0, 3, 200), (2, 12, 640)]},
            ]),
            (0, '\\Pack\\Bundle', 'Pack', [
                {'key': 'a.gn', 'title': '包裡第一首', 'artist': 'A', 'pack_id': 'sha256:a', 'format': 3, 'charts': [(2, 9, 500)]},
                {'key': 'b.gn', 'title': '包裡第二首', 'artist': 'B', 'pack_id': 'sha256:b', 'format': 3, 'charts': [(2, 10, 520)]},
            ]),
        ])
        self.database = base / 'tool' / 'data' / 'library.sqlite3'
        self.database.parent.mkdir(parents=True)
        with LibraryDatabase(self.database, []):
            pass
        self.sync = GameSync(self.database, self.database.parent)
        self.sync.configure(str(self.game))

    def write_csv(self, rows):
        (self.game / 'dance_Data' / 'StreamingAssets' / 'song_table.csv').write_bytes(csv_bytes(rows))

    def write_cache(self, folders, version=35):
        (self.data / 'CACHE' / 'external_song_cache.json').write_bytes(
            cache_bytes([str(self.songs_root)], folders, version=version)
        )

    def append(self, *lines, newline=True):
        with open(self.character / 'results.jsonl', 'ab') as handle:
            for i, line in enumerate(lines):
                text = line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)
                handle.write(text.encode('utf-8') + (b'\n' if newline or i < len(lines) - 1 else b''))

    def db(self):
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        return closing(connection)

    def records(self):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM play_records ORDER BY record_id')]


def external_line(fixture, **changes):
    song = {'kind': 'external', 'title': '外部曲', 'artist': '作者', 'packId': 'sha256:abc',
            'folder': str(fixture.external), 'songKey': '', 'chart': str(fixture.external / 'song.sm'),
            'chartIndex': 0, 'format': 2}
    song.update(changes.pop('song', {}))
    return official_line(song=song, difficulty='hard', level=12, chartJudged=640,
                         perfect=300, cool=20, bad=5, miss=15, maxCombo=90, score=20000,
                         failed=True, online=False, host=True, mode=0, players=1, **changes)


# ---------------------------------------------------------------- cache reader


class SongCacheTests(unittest.TestCase):
    def test_reads_every_song_with_its_folder_and_charts(self):
        for version in (35, 36, 37):
            with self.subTest(version=version):
                cache = song_cache.parse(cache_bytes(['C:\\Songs'], [
                    (0, '\\Pack\\Song', 'Pack', [
                        {'key': '', 'title': '歌', 'artist': '人', 'pack_id': 'sha256:1', 'charts': [(0, 3, 100), (2, 11, 480)]},
                    ]),
                    (0, '\\Pack\\Bundle', 'Pack', [
                        {'key': 'x.gn', 'title': 'X', 'artist': '', 'pack_id': 'sha256:x', 'format': 3, 'charts': [(1, 5, 200)]},
                        {'key': 'y.gn', 'title': 'Y', 'artist': '', 'pack_id': 'sha256:y', 'format': 3, 'charts': []},
                    ]),
                ], version=version))
                self.assertEqual(version, cache.version)
                self.assertEqual(['C:\\Songs'], cache.roots)
                self.assertEqual(3, len(cache.songs))
                first = cache.songs[0]
                self.assertEqual('C:\\Songs\\Pack\\Song', first.folder)
                self.assertEqual('Pack\\Song', first.relative_folder)
                self.assertEqual(('歌', '人', 'sha256:1', 'Pack'), (first.title, first.artist, first.pack_id, first.group))
                self.assertEqual([(0, 3, 100), (2, 11, 480)], [(c.slot, c.level, c.notes) for c in first.charts])
                self.assertEqual('C:\\Songs\\Pack\\Song\\song.sm', first.charts[0].file)
                self.assertEqual(['x.gn', 'y.gn'], [s.song_key for s in cache.songs[1:]])

    def test_refuses_an_unknown_version_instead_of_guessing(self):
        with self.assertRaisesRegex(song_cache.CacheFormatError, '遊戲已更新.*版本 38.*請更新 DanceScore'):
            song_cache.parse(cache_bytes(['C:\\Songs'], [], version=38))

    def test_reads_a_real_v37_cache_trimmed_to_one_folder(self):
        # Bytes cut from a game-written v37 cache; only the root was replaced with C:\\Songs.
        cache = song_cache.read(Path(__file__).parent / 'fixtures' / 'song_cache_v37.bin')
        self.assertEqual(37, cache.version)
        self.assertEqual(['C:\\Songs'], cache.roots)
        [song] = cache.songs
        self.assertEqual('C:\\Songs\\Alice 4th complete step\\agony', song.folder)
        self.assertEqual(('agony', 'KOTOKO', 2), (song.title, song.artist, song.format))
        self.assertEqual(
            [(0, 5, 226), (1, 6, 317), (2, 20, 964)],
            [(c.slot, c.level, c.notes) for c in song.charts],
        )
        self.assertEqual('C:\\Songs\\Alice 4th complete step\\agony\\agony.sm', song.charts[0].file)

    def test_refuses_other_files_and_truncated_or_padded_data(self):
        for version in (35, 36, 37):
            good = cache_bytes(['C:\\Songs'], [(0, '\\P\\S', 'P', [
                {'key': '', 'title': 'A', 'artist': '', 'pack_id': '', 'charts': [(0, 1, 10)]}])], version=version)
            for broken in (b'{"songs":[]}', good[:-3], good + b'\x00'):
                with self.subTest(version=version, size=len(broken)), self.assertRaises(song_cache.CacheFormatError):
                    song_cache.parse(broken)


# ---------------------------------------------------------------- game folder


class GameFolderTests(unittest.TestCase):
    def test_data_root_override_and_characters(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = GameFixture(Path(temp))
            offline = fixture.data / 'PROFILE' / '00000000'
            offline.mkdir(parents=True)
            retired = fixture.data / 'PROFILE' / 'accounts' / 'acc' / '_retired' / 'old'
            retired.mkdir(parents=True)
            folder = resolve(str(fixture.game / 'dance.exe'))  # pointing at the exe works too
            self.assertEqual(fixture.game, folder.game_dir)
            self.assertEqual(fixture.data.resolve(), folder.data_dir.resolve())
            names = [(c.name, c.account) for c in character_results(folder.profile_dir)]
            self.assertEqual([('00000000', None), ('Eithwa', 'acc')], names)

    def test_a_folder_without_the_game_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(GameFolderError, 'dance.exe'):
                resolve(temp)
            with self.assertRaises(GameFolderError):
                resolve('')

    def test_default_data_folder_without_override(self):
        with tempfile.TemporaryDirectory() as temp:
            game = Path(temp)
            (game / 'dance.exe').write_bytes(b'')
            self.assertEqual(game.resolve() / 'DATA', resolve(str(game)).data_dir)


# ---------------------------------------------------------------- results


class GameSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fixture = GameFixture(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_official_result_becomes_a_formal_record_with_lamp_and_best(self):
        self.fixture.append(official_line())
        status = self.fixture.sync.run_once()
        self.assertEqual('watching', status['state'], status)
        self.assertEqual(1, status['imported_total'])
        [record] = self.fixture.records()
        self.assertEqual(('COMPLETED', 'AC', 1482, 1494, 'verified_auto'),
                         (record['completion_status'], record['lamp_status'], record['ex_score'],
                          record['max_score'], record['confirmation_method']))
        self.assertEqual((747, 52703, 'A++', 18), (record['max_combo'], record['game_score'], record['grade'], record['game_level']))
        with self.fixture.db() as db:
            best = db.execute("SELECT highest_ex_score,best_clear_lamp FROM difficulty_bests WHERE difficulty='HARD' "
                              "AND highest_ex_score IS NOT NULL").fetchone()
            session = db.execute('SELECT * FROM play_sessions').fetchone()
        self.assertEqual((1482, 'AC'), tuple(best))
        self.assertEqual(('Eithwa', 'multiplayer', 0, 'official'),
                         (session['player_name'], session['play_mode'], session['is_host'], session['source_type']))
        evidence = json.loads(record['evidence_json'])
        self.assertEqual('FIRST AC', evidence['achievement_feedback']['primary'])

    def test_results_show_up_in_recent_update(self):
        # 遊戲來的成績沒有 OCR 審核:Recent Update 用那一行自己的時間核對,不能因此全部跳過。
        from dance_results.recent_updates import recent_updates
        self.fixture.append(
            official_line(at='2026-11-17T12:00:00Z', perfect=700, cool=47),
            official_line(at='2026-11-17T12:10:00Z', perfect=735, cool=12),
            official_line(at='2026-11-17T12:20:00Z', perfect=600, cool=147),
        )
        self.fixture.sync.run_once()
        with self.fixture.db() as db:
            db.row_factory = sqlite3.Row
            result = recent_updates(db)
        self.assertEqual(1, result['skipped_unproven_records'], '只有第三局(比較低)不算刷新')
        [update] = result['updates']  # one row per chart: its latest improvement
        self.assertEqual(('NEW SCORE', 1447, 1482), (update['update_type'], update['previous_best_ex'], update['new_best_ex']))

    def test_each_line_is_imported_once(self):
        self.fixture.append(official_line())
        self.fixture.sync.run_once()
        self.fixture.sync.run_once()
        # Losing the read position (state file deleted) must not duplicate anything.
        self.fixture.sync.state_path.unlink()
        self.fixture.sync.run_once()
        self.assertEqual(1, len(self.fixture.records()))

    def test_a_line_still_being_written_waits_for_its_newline(self):
        text = json.dumps(official_line(), ensure_ascii=False)
        self.fixture.append(text[:40], newline=False)
        self.fixture.sync.run_once()
        self.assertEqual([], self.fixture.records())
        with open(self.fixture.character / 'results.jsonl', 'ab') as handle:
            handle.write(text[40:].encode('utf-8') + b'\n')
        self.fixture.sync.run_once()
        self.assertEqual(1, len(self.fixture.records()))

    def test_game_over_is_saved_as_failed_with_the_whole_chart_as_max(self):
        self.fixture.append(external_line(self.fixture))
        status = self.fixture.sync.run_once()
        self.assertEqual([], status['rejected'])
        [record] = self.fixture.records()
        self.assertEqual(('FAILED', 'FAILED', 620, 1280), (record['completion_status'], record['lamp_status'],
                                                            record['ex_score'], record['max_score']))

    def test_external_songs_come_from_the_game_cache_one_row_per_song(self):
        self.fixture.sync.run_once()
        with self.fixture.db() as db:
            rows = db.execute("SELECT s.latest_title,s.folder_key,p.name FROM songs s JOIN packs p USING(pack_id) "
                              "WHERE s.source_type='custom' ORDER BY s.folder_key").fetchall()
            hard = db.execute("SELECT d.game_level,d.total_notes,d.notes_source FROM game_difficulties d JOIN songs s USING(song_id) "
                              "WHERE s.latest_title='外部曲' AND d.difficulty='HARD'").fetchone()
        self.assertEqual(['包裡第一首', '包裡第二首', '外部曲'], [r['latest_title'] for r in rows])
        self.assertEqual({'Pack'}, {r['name'] for r in rows})
        self.assertEqual((12, 640, 'game_screen'), tuple(hard))

    def test_a_moved_song_is_found_by_its_pack_id(self):
        line = external_line(self.fixture, song={'folder': str(self.fixture.songs_root / 'Old' / 'Place')})
        self.fixture.append(line)
        self.fixture.sync.run_once()
        [record] = self.fixture.records()
        with self.fixture.db() as db:
            folder_key = db.execute('SELECT s.folder_key FROM game_difficulties d JOIN songs s USING(song_id) '
                                    'WHERE d.difficulty_id=?', (record['difficulty_id'],)).fetchone()[0]
            copies = db.execute("SELECT count(*) FROM songs WHERE latest_title='外部曲'").fetchone()[0]
        self.assertEqual('pack/song', folder_key, '要記在原本那首歌上,不是另外新建一首')
        self.assertEqual(1, copies)

    def test_an_external_song_unknown_to_the_cache_is_still_saved(self):
        folder = self.fixture.songs_root / 'Downloads' / 'New Song'
        self.fixture.append(external_line(self.fixture, song={'folder': str(folder), 'packId': 'sha256:new', 'title': '剛下載'}))
        status = self.fixture.sync.run_once()
        self.assertEqual(1, status['imported_total'], status)
        with self.fixture.db() as db:
            self.assertEqual(1, db.execute("SELECT count(*) FROM songs WHERE latest_title='剛下載'").fetchone()[0])

    def test_unknown_official_song_waits_until_song_table_lists_it(self):
        self.fixture.append(official_line(song={'kind': 'official', 'title': 'New', 'gn': 'sdom9999k.gn', 'fileId': 19999},
                                          level=5, chartJudged=300, perfect=300, cool=0, maxCombo=300))
        status = self.fixture.sync.run_once()
        self.assertEqual(1, len(status['pending']))
        self.assertEqual([], self.fixture.records())
        self.fixture.write_csv([k_row(), k_row(fileId='19999', gn='sdom9999k.gn', title='New', lvHard='5', notesHard='300')])
        status = self.fixture.sync.run_once()
        self.assertEqual([], status['pending'])
        self.assertEqual('ACP', self.fixture.records()[0]['lamp_status'])

    def test_a_bad_line_is_reported_and_does_not_block_the_next(self):
        self.fixture.append('{not json', official_line(maxCombo=9999), official_line(at='2026-11-17T12:50:00Z'))
        status = self.fixture.sync.run_once()
        self.assertEqual(2, len(status['rejected']))
        self.assertEqual(1, len(self.fixture.records()))

    def test_the_game_is_trusted_when_its_lv_or_note_count_differs_from_the_csv(self):
        self.fixture.append(official_line(level=17, chartJudged=748, perfect=736))
        self.fixture.sync.run_once()
        [record] = self.fixture.records()
        self.assertEqual((17, 748, 'AC'), (record['game_level'], record['total_notes'], record['lamp_status']))

    def test_song_table_edits_update_the_catalog_in_place(self):
        self.fixture.sync.run_once()
        self.fixture.write_csv([k_row(title='Silly-Go-Round (new)', notesHard='750')])
        self.fixture.sync.run_once()
        with self.fixture.db() as db:
            song = db.execute("SELECT song_id,latest_title FROM songs WHERE source_type='official'").fetchall()
            notes = db.execute("SELECT total_notes FROM game_difficulties d JOIN songs s USING(song_id) "
                               "WHERE s.source_type='official' AND d.difficulty='HARD'").fetchone()[0]
        self.assertEqual(['Silly-Go-Round (new)'], [r['latest_title'] for r in song])
        self.assertEqual(750, notes)

    def test_backups_are_taken_once_per_batch_and_pruned(self):
        created = []
        directory = self.fixture.database.parent / 'backups'
        for minute in range(12):
            before = set(directory.glob('*.pre-game-sync.*.sqlite3'))
            self.fixture.append(official_line(at=f'2026-11-17T13:{minute:02d}:00Z'))
            self.fixture.sync.run_once()
            after = set(directory.glob('*.pre-game-sync.*.sqlite3'))
            [newest] = after - before
            created.append(newest)
        backups = list(directory.glob('*.pre-game-sync.*.sqlite3'))
        self.assertEqual(10, len(backups))
        self.assertEqual(set(created[-10:]), set(backups))
        self.assertEqual(12, len(self.fixture.records()))

    def test_passes_that_write_nothing_take_no_backup(self):
        directory = self.fixture.database.parent / 'backups'
        self.fixture.write_csv([])
        self.fixture.sync.run_once(retry_catalog=True)
        self.fixture.append(official_line(), {**external_line(self.fixture), 'failed': False})
        for _ in range(3):
            status = self.fixture.sync.run_once()
            self.fixture.sync.rescan()
            self.fixture.sync.retry_rejected()
        self.assertEqual((1, 1), (len(status['pending']), len(status['rejected'])))
        self.assertEqual([], list(directory.glob('*.pre-game-sync.*.sqlite3')))
        self.fixture.write_csv([k_row()])
        self.fixture.sync.run_once(retry_catalog=True)
        self.assertEqual(1, len(list(directory.glob('*.pre-game-sync.*.sqlite3'))))
        self.assertEqual(1, len(self.fixture.records()))

    def test_unlink_error_is_logged_without_failing_committed_sync(self):
        directory = self.fixture.database.parent / 'backups'
        directory.mkdir(parents=True, exist_ok=True)
        old = []
        for index in range(12):
            path = directory / (
                f'{self.fixture.database.stem}.pre-game-sync.'
                f'20000101T000000{index:06d}Z.1234abcd.sqlite3'
            )
            path.touch()
            old.append(path)
        unlink = Path.unlink

        def refuse_locked(path, *args, **kwargs):
            # Pruning must happen only after the result transaction commits.
            self.assertEqual(1, len(self.fixture.records()))
            if path == old[0]:
                raise TypeError('backup unlink failed')
            return unlink(path, *args, **kwargs)

        self.fixture.append(official_line())
        with patch.object(Path, 'unlink', refuse_locked):
            with self.assertLogs('dance_results.sqlite_safety', level='WARNING') as logs:
                status = self.fixture.sync.run_once()
        self.assertEqual('watching', status['state'], status)
        self.assertEqual(1, status['imported_total'])
        self.assertIn(str(old[0]), '\n'.join(logs.output))
        self.assertTrue(old[0].exists())
        self.assertFalse(old[1].exists())
        self.assertFalse(old[2].exists())
        self.assertEqual(11, len(list(directory.glob('*.pre-game-sync.*.sqlite3'))))

    def test_directory_error_is_logged_without_failing_committed_sync(self):
        self.fixture.append(official_line())
        iterdir = Path.iterdir
        directory = self.fixture.database.parent / 'backups'
        before = set(directory.glob('*.pre-game-sync.*.sqlite3'))

        def refuse_backups(path):
            if path == directory:
                self.assertEqual(1, len(self.fixture.records()))
                raise ValueError('backup directory scan failed')
            return iterdir(path)

        with patch.object(Path, 'iterdir', refuse_backups):
            with self.assertLogs('dance_results.sqlite_safety', level='WARNING') as logs:
                status = self.fixture.sync.run_once()
        self.assertEqual('watching', status['state'], status)
        self.assertEqual(1, status['imported_total'])
        self.assertIn('backup directory scan failed', '\n'.join(logs.output))
        after = set(directory.glob('*.pre-game-sync.*.sqlite3'))
        self.assertEqual(1, len(after - before))
        self.assertTrue(before <= after)

    def test_bom_prefixed_result_line_imports_and_preserves_non_bom_identity(self):
        first = official_line(at='2026-11-17T12:42:16Z')
        second = official_line(at='2026-11-17T12:45:00Z', perfect=700, cool=47)
        raw_first = json.dumps(first, ensure_ascii=False).encode('utf-8')
        raw_second = json.dumps(second, ensure_ascii=False).encode('utf-8')
        expected_sha = hashlib.sha256(raw_first).hexdigest()
        self.assertEqual(
            (expected_sha, 'game-log:' + expected_sha, 'game-' + expected_sha[:40]),
            line_identity(raw_first),
        )
        self.assertEqual(line_identity(raw_first), line_identity(b'\xef\xbb\xbf' + raw_first))
        self.assertEqual(parse_line(raw_first), parse_line(b'\xef\xbb\xbf' + raw_first))

        with open(self.fixture.character / 'results.jsonl', 'wb') as handle:
            handle.write(b'\xef\xbb\xbf' + raw_first + b'\r\n')
            handle.write(b'\xef\xbb\xbf\r\n')
            handle.write(raw_second + b'\n')

        status = self.fixture.sync.run_once()
        self.assertEqual([], status['rejected'])
        self.assertEqual(2, status['imported_total'])
        records = self.fixture.records()
        self.assertEqual(2, len(records))
        self.assertEqual('game-log:' + expected_sha, records[0]['review_id'])
        self.assertEqual('game-' + expected_sha[:40], records[0]['session_id'])
        evidence = json.loads(records[0]['evidence_json'])
        self.assertFalse(evidence['game_result_line'].startswith('\ufeff'))

        self.fixture.sync.state_path.unlink()
        resync = self.fixture.sync.run_once()
        self.assertEqual([], resync['rejected'])
        self.assertEqual(2, len(self.fixture.records()))

    def test_bom_prefixed_pending_line_retries_cleanly(self):
        pending_line = official_line(
            song={'kind': 'official', 'title': 'New BOM', 'gn': 'sdom9998k.gn', 'fileId': 19998},
            level=5, chartJudged=300, perfect=300, cool=0, maxCombo=300,
        )
        raw = json.dumps(pending_line, ensure_ascii=False).encode('utf-8')
        with open(self.fixture.character / 'results.jsonl', 'wb') as handle:
            handle.write(b'\xef\xbb\xbf' + raw + b'\n')
        status = self.fixture.sync.run_once()
        self.assertEqual([], status['rejected'])
        self.assertEqual(1, len(status['pending']))
        self.fixture.write_csv([
            k_row(),
            k_row(fileId='19998', gn='sdom9998k.gn', title='New BOM', lvHard='5', notesHard='300'),
        ])
        status = self.fixture.sync.run_once()
        self.assertEqual([], status['pending'])
        self.assertEqual([], status['rejected'])
        self.assertEqual(1, len(self.fixture.records()))

    def test_write_json_uses_unique_temp_files_and_cleans_up_on_error(self):
        target = self.fixture.database.parent / 'atomic-test.json'
        _write_json(target, {'version': 1})
        seen_temps: list[Path] = []

        def fail_replace(src, dst):
            seen_temps.append(Path(src))
            raise OSError('simulated replace failure')

        with patch.object(os, 'replace', fail_replace):
            with self.assertRaisesRegex(OSError, 'simulated replace failure'):
                _write_json(target, {'version': 2})

        self.assertEqual(1, len(seen_temps))
        self.assertNotEqual(target.with_name(target.name + '.tmp'), seen_temps[0])
        self.assertFalse(seen_temps[0].exists())
        self.assertEqual([], list(target.parent.glob(target.name + '.*.tmp')))
        self.assertEqual({'version': 1}, json.loads(target.read_text(encoding='utf-8')))

    def test_concurrent_configure_and_selected_character_never_race(self):
        other = self.fixture.data / 'PROFILE' / '00000001'
        other.mkdir(parents=True)
        (other / 'profile.json').write_text(
            json.dumps({'name': 'Runner2', 'lastPlayedAt': '2026-11-18T00:00:00Z'}),
            encoding='utf-8',
        )
        folder = resolve(str(self.fixture.game))
        keys = ['accounts/acc/656974687761', '00000001']
        errors: list[BaseException] = []
        barrier = threading.Barrier(6)

        def configure_worker(worker_id: int) -> None:
            try:
                barrier.wait(timeout=5)
                for step in range(40):
                    self.fixture.sync.configure(
                        str(self.fixture.game),
                        keys[(worker_id + step) % len(keys)],
                        wake=False,
                    )
            except BaseException as error:
                errors.append(error)

        def selected_worker() -> None:
            try:
                barrier.wait(timeout=5)
                for _ in range(40):
                    self.fixture.sync.selected_character(folder)
                    self.fixture.sync.status()
            except BaseException as error:
                errors.append(error)

        class SubsetFolder:
            def __init__(self, base_folder, only_key: str):
                self.game_dir = base_folder.game_dir
                self._only_key = only_key
                self._base = base_folder

            def characters(self):
                return [c for c in self._base.characters() if c.key == self._only_key]

        subset_folder = SubsetFolder(folder, '00000001')

        def fallback_worker() -> None:
            try:
                barrier.wait(timeout=5)
                for _ in range(40):
                    chosen = self.fixture.sync.selected_character(subset_folder)
                    self.assertIsNotNone(chosen)
            except BaseException as error:
                errors.append(error)

        threads = [
            threading.Thread(target=configure_worker, args=(0,)),
            threading.Thread(target=configure_worker, args=(1,)),
            threading.Thread(target=selected_worker),
            threading.Thread(target=selected_worker),
            threading.Thread(target=fallback_worker),
            threading.Thread(target=fallback_worker),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())

        self.assertEqual([], errors)
        settings = json.loads(self.fixture.sync.settings_path.read_text(encoding='utf-8'))
        self.assertEqual(str(folder.game_dir), settings['game_dir'])
        self.assertIn(settings['character'], keys)
        self.assertEqual([], list(self.fixture.sync.settings_path.parent.glob('game-settings.json*.tmp')))

    def test_gn_and_malody_external_songs_use_unknown_format_status(self):
        self.fixture.write_cache([
            (0, '\\Pack\\OsuSong', 'Pack', [
                {'key': '', 'title': 'OsuSong', 'artist': 'A', 'pack_id': 'sha256:osu', 'format': 1, 'charts': [(2, 5, 100)]},
            ]),
            (0, '\\Pack\\SmSong', 'Pack', [
                {'key': '', 'title': 'SmSong', 'artist': 'B', 'pack_id': 'sha256:sm', 'format': 2, 'charts': [(2, 6, 120)]},
            ]),
            (0, '\\Pack\\GnPack', 'Pack', [
                {'key': 'a.gn', 'title': 'GnSong', 'artist': 'C', 'pack_id': 'sha256:gn', 'format': 3, 'charts': [(2, 7, 140)]},
            ]),
            (0, '\\Pack\\MalodySong', 'Pack', [
                {'key': '', 'title': 'MalodySong', 'artist': 'D', 'pack_id': 'sha256:mc', 'format': 4, 'charts': [(2, 8, 160)]},
            ]),
        ])
        unknown_folder = self.fixture.songs_root / 'Downloads' / 'UnknownMalody'
        self.fixture.append(external_line(
            self.fixture,
            song={
                'folder': str(unknown_folder),
                'packId': 'sha256:unknown-mc',
                'title': 'UnknownMalody',
                'format': 4,
            },
        ))
        status = self.fixture.sync.run_once()
        self.assertEqual([], status['rejected'])
        with self.fixture.db() as db:
            formats = {
                row['latest_title']: (row['source_format'], row['format_status'])
                for row in db.execute("SELECT latest_title,source_format,format_status FROM songs WHERE source_type='custom'")
            }
        self.assertEqual(('osu', 'single'), formats['OsuSong'])
        self.assertEqual(('sm', 'single'), formats['SmSong'])
        self.assertEqual((None, 'unknown'), formats['GnSong'])
        self.assertEqual((None, 'unknown'), formats['MalodySong'])
        self.assertEqual((None, 'unknown'), formats['UnknownMalody'])

    def test_reappearing_external_song_restores_is_present_without_title_change(self):
        self.fixture.sync.run_once()
        with self.fixture.db() as db:
            db.execute("UPDATE songs SET is_present=0 WHERE latest_title='外部曲'")
            db.execute(
                "UPDATE songs SET is_present=0,payload_json='{}',latest_title='Legacy Title' "
                "WHERE latest_title='包裡第一首'"
            )
            db.commit()

        cache = song_cache.read(self.fixture.data / 'CACHE' / 'external_song_cache.json')
        with self.fixture.sync._write() as db:
            stats = sync_external(db, cache)

        self.assertGreaterEqual(stats['external_updated'], 2)
        with self.fixture.db() as db:
            rows = {
                row['folder_key']: (row['is_present'], row['latest_title'])
                for row in db.execute("SELECT folder_key,is_present,latest_title FROM songs WHERE source_type='custom'")
            }
        self.assertEqual((1, '外部曲'), rows['pack/song'])
        self.assertEqual((1, 'Legacy Title'), rows['pack/bundle|a.gn'])

    def test_sync_official_updates_file_id_when_csv_changes(self):
        self.fixture.sync.run_once()
        with self.fixture.db() as db:
            before = db.execute(
                "SELECT song_id,file_id FROM official_song_sources WHERE gn='sdom5023k.gn'"
            ).fetchone()
        self.assertEqual('15023', before['file_id'])

        self.fixture.write_csv([k_row(fileId='25023')])
        self.fixture.sync.run_once()
        with self.fixture.db() as db:
            after = db.execute(
                "SELECT song_id,file_id FROM official_song_sources WHERE gn='sdom5023k.gn'"
            ).fetchone()
            count = db.execute("SELECT count(*) FROM official_song_sources WHERE gn='sdom5023k.gn'").fetchone()[0]
        self.assertEqual(1, count)
        self.assertEqual(before['song_id'], after['song_id'])
        self.assertEqual('25023', after['file_id'])

    def test_rejected_records_persist_across_restarts_deduplicated_and_bounded(self):
        bad_lines = [f'{{bad-{index}' for index in range(60)]
        self.fixture.append(*bad_lines)
        status = self.fixture.sync.run_once()
        self.assertEqual(50, len(status['rejected']))
        expected_offsets = sorted(item['offset'] for item in status['rejected'])
        all_offsets = []
        offset = 0
        for line in bad_lines:
            all_offsets.append(offset)
            offset += len(line.encode('utf-8')) + 1
        self.assertEqual(all_offsets[-50:], expected_offsets)

        restarted = GameSync(self.fixture.database, self.fixture.database.parent)
        self.assertEqual(status['rejected'], restarted.status()['rejected'])
        after_sync = restarted.run_once()
        self.assertEqual(status['rejected'], after_sync['rejected'])

        state = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        for entry in state['files'].values():
            entry['offset'] = 0
        self.fixture.sync.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        deduped = restarted.run_once()
        self.assertEqual(50, len(deduped['rejected']))
        self.assertEqual(50, len({(item['file'], item['offset']) for item in deduped['rejected']}))

    def test_legacy_game_sync_state_without_rejected_key_loads_cleanly(self):
        folder = resolve(str(self.fixture.game))
        legacy_state = {
            'game_dir': str(folder.game_dir),
            'files': {},
            'catalog': {},
            'pending': {},
        }
        self.fixture.sync.state_path.write_text(json.dumps(legacy_state, ensure_ascii=False, indent=2), encoding='utf-8')
        restarted = GameSync(self.fixture.database, self.fixture.database.parent)
        self.assertEqual([], restarted.status()['rejected'])
        status = restarted.run_once()
        self.assertEqual('watching', status['state'])
        self.assertEqual([], status['rejected'])
        saved = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        self.assertEqual([], saved['rejected'])

    def test_unsupported_cache_version_fails_fast_backs_off_and_stops_rewriting_state(self):
        from dance_results import game_sync

        self.fixture.write_cache([], version=38)
        sync_official_calls = 0
        db_write_calls = 0
        cache_read_calls = 0
        state_write_calls = 0
        real_sync_official = game_sync.sync_official
        real_db_write = self.fixture.sync._write
        real_cache_read = song_cache.read
        real_write_json = game_sync._write_json

        def counted_sync_official(*args, **kwargs):
            nonlocal sync_official_calls
            sync_official_calls += 1
            return real_sync_official(*args, **kwargs)

        def counted_db_write():
            nonlocal db_write_calls
            db_write_calls += 1
            return real_db_write()

        def counted_cache_read(path):
            nonlocal cache_read_calls
            cache_read_calls += 1
            return real_cache_read(path)

        def counted_write_json(path, data):
            nonlocal state_write_calls
            if Path(path) == self.fixture.sync.state_path:
                state_write_calls += 1
            return real_write_json(path, data)

        with (
            patch.object(game_sync, 'sync_official', side_effect=counted_sync_official),
            patch.object(self.fixture.sync, '_write', side_effect=counted_db_write),
            patch.object(song_cache, 'read', side_effect=counted_cache_read),
            patch.object(game_sync, '_write_json', side_effect=counted_write_json),
        ):
            first = self.fixture.sync.run_once()
            second = self.fixture.sync.run_once()
            third = self.fixture.sync.run_once()

        self.assertEqual('watching', first['state'])
        self.assertIn('版本 38', first['last_error'] or '')
        self.assertEqual(first['last_error'], second['last_error'])
        self.assertEqual(first['last_error'], third['last_error'])
        self.assertEqual(0, sync_official_calls)
        self.assertEqual(0, db_write_calls)
        self.assertEqual(1, cache_read_calls)
        self.assertLessEqual(state_write_calls, 1)

    def test_sync_now_clears_cached_catalog_failure_and_retries(self):
        self.fixture.write_cache([], version=38)
        cache_read_calls = 0
        db_write_calls = 0
        real_cache_read = song_cache.read
        real_db_write = self.fixture.sync._write

        def counted_cache_read(path):
            nonlocal cache_read_calls
            cache_read_calls += 1
            return real_cache_read(path)

        def counted_db_write():
            nonlocal db_write_calls
            db_write_calls += 1
            return real_db_write()

        with (
            patch.object(song_cache, 'read', side_effect=counted_cache_read),
            patch.object(self.fixture.sync, '_write', side_effect=counted_db_write),
        ):
            first = self.fixture.sync.run_once()
            self.fixture.sync.run_once()
            manual = self.fixture.sync.sync_now()
            after_manual = self.fixture.sync.run_once()

        self.assertIn('版本 38', first['last_error'] or '')
        self.assertEqual(first['last_error'], manual['last_error'])
        self.assertEqual(first['last_error'], after_manual['last_error'])
        self.assertEqual(2, cache_read_calls)
        self.assertEqual(0, db_write_calls)

    def test_updating_cache_to_v36_recovers_and_idle_ticks_skip_writes(self):
        from dance_results import game_sync

        self.fixture.write_cache([], version=38)
        failed = self.fixture.sync.run_once()
        self.assertIn('版本 38', failed['last_error'] or '')

        cache_path = self.fixture.data / 'CACHE' / 'external_song_cache.json'
        self.fixture.write_cache([
            (0, '\\Pack\\SongV36', 'Pack', [
                {'key': '', 'title': 'V36外部曲', 'artist': '作者36', 'pack_id': 'sha256:v36', 'charts': [(2, 15, 720)]},
            ]),
        ], version=36)
        stat = cache_path.stat()
        os.utime(cache_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

        recovered = self.fixture.sync.run_once()
        self.assertIsNone(recovered['last_error'])
        self.assertEqual(36, recovered['catalog']['cache_version'])
        self.assertTrue(recovered['last_run']['catalog_changed'])
        with self.fixture.db() as db:
            row = db.execute(
                "SELECT s.latest_title, d.game_level, d.total_notes "
                "FROM songs s JOIN game_difficulties d USING(song_id) "
                "WHERE s.latest_title='V36外部曲' AND d.difficulty='HARD'"
            ).fetchone()
        self.assertEqual(('V36外部曲', 15, 720), tuple(row))

        state_write_calls = 0
        db_write_calls = 0
        real_write_json = game_sync._write_json
        real_db_write = self.fixture.sync._write

        def counted_write_json(path, data):
            nonlocal state_write_calls
            if Path(path) == self.fixture.sync.state_path:
                state_write_calls += 1
            return real_write_json(path, data)

        def counted_db_write():
            nonlocal db_write_calls
            db_write_calls += 1
            return real_db_write()

        with (
            patch.object(game_sync, '_write_json', side_effect=counted_write_json),
            patch.object(self.fixture.sync, '_write', side_effect=counted_db_write),
        ):
            idle_one = self.fixture.sync.run_once()
            idle_two = self.fixture.sync.run_once()

        self.assertIsNone(idle_one['last_error'])
        self.assertIsNone(idle_two['last_error'])
        self.assertFalse(idle_one['last_run']['catalog_changed'])
        self.assertFalse(idle_two['last_run']['catalog_changed'])
        self.assertEqual(0, state_write_calls)
        self.assertEqual(0, db_write_calls)

    def test_malformed_csv_fails_before_db_write_and_configure_clears_failure(self):
        (self.fixture.game / 'dance_Data' / 'StreamingAssets' / 'song_table.csv').write_text(
            'broken,header\n1,2\n', encoding='utf-8'
        )
        db_write_calls = 0
        real_db_write = self.fixture.sync._write

        def counted_db_write():
            nonlocal db_write_calls
            db_write_calls += 1
            return real_db_write()

        with patch.object(self.fixture.sync, '_write', side_effect=counted_db_write):
            failed = self.fixture.sync.run_once()
        self.assertIsNotNone(failed['last_error'])
        self.assertEqual(0, db_write_calls)

        other = GameFixture(Path(self.temp.name) / 'other_game')
        self.fixture.sync.configure(str(other.game), wake=False)
        self.fixture.sync.configure(str(self.fixture.game), wake=False)
        csv_read_calls = 0
        from dance_results import game_sync
        real_read_catalog = game_sync.read_catalog

        def counted_read_catalog(*args, **kwargs):
            nonlocal csv_read_calls
            csv_read_calls += 1
            return real_read_catalog(*args, **kwargs)

        with patch.object(game_sync, 'read_catalog', side_effect=counted_read_catalog):
            retried = self.fixture.sync.run_once()
        self.assertIsNotNone(retried['last_error'])
        self.assertEqual(1, csv_read_calls)


class SkippedRecordTests(unittest.TestCase):
    """Skipped lines can be seen, reported without private data, and read again from the start."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fixture = GameFixture(Path(self.temp.name))
        # The real case: an online song whose judgements are one short of the chart.
        self.short = official_line(perfect=734, maxCombo=700, at='2026-11-17T18:19:14Z')

    def tearDown(self):
        self.temp.cleanup()

    def test_a_skipped_line_keeps_song_time_chart_and_judgements(self):
        self.fixture.append(self.short)
        [item] = self.fixture.sync.run_once()['rejected']
        self.assertEqual(
            {'title': 'Silly-Go-Round', 'at': '2026-11-17T18:19:14Z', 'difficulty': 'HARD', 'level': 18,
             'grade': 'A++', 'perfect': 734, 'cool': 12, 'bad': 0, 'miss': 0, 'max_combo': 700,
             'chart_judged': 747, 'failed': False, 'online': True, 'offset': 0},
            {k: v for k, v in item.items() if k not in ('file', 'reason')},
        )
        self.assertIn('746', item['reason'])
        self.assertNotIn('player', item)
        # Retrying a line that still cannot be saved keeps its details.
        self.fixture.sync.retry_rejected()
        self.assertEqual('Silly-Go-Round', self.fixture.sync.status()['rejected'][0]['title'])

    def test_unreadable_lines_are_listed_without_details(self):
        self.fixture.append('{not json')
        [item] = self.fixture.sync.run_once()['rejected']
        self.assertEqual({'file', 'offset', 'reason'}, set(item))

    def test_rescan_finds_silently_skipped_lines_and_never_duplicates_plays(self):
        self.fixture.append(official_line(), self.short, official_line(at='2026-11-17T13:00:00Z'))
        self.fixture.sync.run_once()
        # Before rejected lines were kept, the skipped line left no trace in game-sync.json.
        state = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        state['rejected'] = []
        self.fixture.sync.state_path.write_text(json.dumps(state), encoding='utf-8')
        self.fixture.sync = GameSync(self.fixture.database, self.fixture.database.parent)
        self.assertEqual([], self.fixture.sync.run_once()['rejected'])
        for _ in range(2):
            status = self.fixture.sync.rescan()
            self.assertEqual(2, len(self.fixture.records()))
            self.assertEqual({'imported': 0, 'rejected': 1}, {k: status['last_run'][k] for k in ('imported', 'rejected')})
            self.assertEqual([len(json.dumps(official_line(), ensure_ascii=False).encode()) + 1],
                             [item['offset'] for item in status['rejected']])

    def test_rescan_saves_a_line_the_state_had_already_passed(self):
        self.fixture.sync.run_once()
        self.fixture.append(official_line())
        results = self.fixture.character / 'results.jsonl'
        state = json.loads(self.fixture.sync.state_path.read_text(encoding='utf-8'))
        state['files'] = {str(results): {'offset': results.stat().st_size}}
        self.fixture.sync.state_path.write_text(json.dumps(state), encoding='utf-8')
        self.assertEqual(0, self.fixture.sync.run_once()['last_run']['imported'])
        self.assertEqual(1, self.fixture.sync.rescan()['last_run']['imported'])
        self.assertEqual(0, self.fixture.sync.rescan()['last_run']['imported'])
        self.assertEqual(1, len(self.fixture.records()))

    def test_report_has_the_details_but_no_paths_or_names(self):
        self.fixture.append(self.short)
        sync = self.fixture.sync
        sync.run_once()
        sync._set(last_error=f"讀不到 '{self.fixture.character / 'results.jsonl'}' (Eithwa)")
        text = sync.report()
        self.assertIn('Silly-Go-Round', text)
        self.assertIn('HARD LV18', text)
        self.assertIn('判定 P734 C12 B0 M0 = 746 / 整首 747', text)
        self.assertIn('連線', text)
        self.assertIn('746', text)
        for private in (self.temp.name, str(self.fixture.game), 'Eithwa', 'acc/656974687761', 'elsewhere', str(Path.home())):
            self.assertNotIn(private.lower(), text.lower(), private)

    def test_http_routes_report_rescan_and_pick_folder(self):
        from urllib.request import Request, urlopen
        from dance_results.gui import create_server

        self.fixture.append(self.short)
        self.fixture.sync.run_once()
        server = create_server(self.fixture.database, game_sync=False)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post(route):
            request = Request(
                f'http://127.0.0.1:{server.server_port}{route}', data=b'{}',
                headers={'X-Dance-Token': server.session_token, 'Content-Type': 'application/json'},
            )
            with urlopen(request, timeout=10) as response:
                return json.loads(response.read())

        try:
            self.assertIn('Silly-Go-Round', post('/api/game/report')['text'])
            self.assertEqual(1, len(post('/api/game/rescan')['rejected']))
            with patch('dance_results.gui.pick_folder', return_value=str(self.fixture.game)) as picker:
                self.assertEqual({'game_dir': str(self.fixture.game)}, post('/api/game/pick-folder'))
            picker.assert_called_once_with(str(self.fixture.game))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class FolderPickerTests(unittest.TestCase):
    def run_picker(self, *, returncode=0, stdout=b''):
        result = subprocess.CompletedProcess([], returncode, stdout, b'')
        with patch('dance_results.game_sync.sys.platform', 'win32'), \
                patch('dance_results.game_sync.subprocess.run', return_value=result) as run:
            return game_sync.pick_folder("D:\\it's; $(evil)"), run

    def test_the_chosen_folder_comes_back_and_text_never_enters_the_command(self):
        picked, run = self.run_picker(stdout='D:\\熱舞 v2\r\n'.encode('utf-8'))
        self.assertEqual('D:\\熱舞 v2', picked)
        command = run.call_args.args[0]
        self.assertTrue(command[0].lower().endswith('powershell.exe'))
        self.assertNotIn('evil', ' '.join(command))
        self.assertEqual("D:\\it's; $(evil)", run.call_args.kwargs['env']['DANCE_PICK_START'])

    def test_cancel_returns_none_and_a_broken_powershell_says_paste_instead(self):
        self.assertIsNone(self.run_picker()[0])
        with self.assertRaisesRegex(GameFolderError, '貼上'):
            self.run_picker(returncode=1)

    def test_only_one_window_at_a_time(self):
        with game_sync._pick_lock, patch('dance_results.game_sync.sys.platform', 'win32'):
            with self.assertRaisesRegex(GameFolderError, '已經開著'):
                game_sync.pick_folder()


class CharacterChoiceTests(unittest.TestCase):
    """Bests and lamps are per library, so only one character's results are followed."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fixture = GameFixture(Path(self.temp.name))
        (self.fixture.character / 'profile.json').write_text(
            json.dumps({'name': 'Eithwa', 'lastPlayedAt': '2026-11-17T13:27:23Z'}), encoding='utf-8')
        self.other = self.fixture.data / 'PROFILE' / '00000001'
        self.other.mkdir(parents=True)
        (self.other / 'profile.json').write_text(
            json.dumps({'name': '淡藍x', 'lastPlayedAt': '2026-10-22T23:21:20Z'}), encoding='utf-8')
        (self.other / 'results.jsonl').write_text(
            json.dumps(official_line(player='淡藍x', at='2026-10-22T23:00:00Z'), ensure_ascii=False) + '\n', encoding='utf-8')
        self.fixture.append(official_line())
        self.fixture.sync.configure(str(self.fixture.game))  # re-pick now that both have results

    def tearDown(self):
        self.temp.cleanup()

    def players(self):
        with self.fixture.db() as db:
            return sorted(r[0] for r in db.execute('SELECT player_name FROM play_sessions'))

    def test_defaults_to_the_most_recently_played_character_and_imports_only_it(self):
        status = self.fixture.sync.run_once()
        self.assertEqual('accounts/acc/656974687761', status['character'])
        self.assertEqual('Eithwa（線上 · acc）', status['character_label'])
        self.assertEqual(['Eithwa'], self.players())
        labels = {c['label']: c['selected'] for c in status['characters']}
        self.assertEqual({'淡藍x（單機）': False, 'Eithwa（線上 · acc）': True}, labels)

    def test_switching_character_follows_the_other_file(self):
        self.fixture.sync.run_once()
        self.fixture.sync.configure(str(self.fixture.game), '00000001')
        self.fixture.sync.run_once()
        self.assertEqual(['Eithwa', '淡藍x'], self.players())

    def test_saving_runs_one_pass_and_says_what_it_did(self):
        status = self.fixture.sync.sync_now()
        self.assertEqual(1, status['last_run']['imported'])
        status = self.fixture.sync.sync_now()
        self.assertEqual(0, status['last_run']['imported'], '第二次按:沒有新成績')

    def test_the_click_counts_results_a_background_pass_stored_first(self):
        # 按下「儲存並同步」的瞬間,背景那一輪剛好先跑完、把成績存掉了:回報仍要算進去,不能說「沒有新成績」。
        sync = self.fixture.sync
        configure = sync.configure

        def configure_then_background_pass(*args, **kwargs):
            result = configure(*args, **kwargs)
            sync.run_once()
            return result

        with patch.object(sync, 'configure', configure_then_background_pass):
            status = sync.save_and_sync(str(self.fixture.game))
        self.assertEqual(1, status['last_run']['imported'])
        self.assertTrue(status['last_run']['catalog_changed'])

    def test_switching_to_another_game_clears_what_was_shown_for_the_old_one(self):
        self.fixture.sync.sync_now()
        other = GameFixture(Path(self.temp.name) / 'second')
        status = self.fixture.sync.save_and_sync(str(other.game))
        self.assertEqual([], status['last_imported'])
        self.assertEqual(0, status['last_run']['imported'])

    def test_saving_the_same_folder_keeps_the_chosen_character(self):
        self.fixture.sync.configure(str(self.fixture.game), '00000001')
        status = self.fixture.sync.configure(str(self.fixture.game))
        self.assertEqual('00000001', status['character'])

    def test_an_unknown_character_is_refused(self):
        with self.assertRaisesRegex(GameFolderError, '沒有這個角色'):
            self.fixture.sync.configure(str(self.fixture.game), 'accounts/acc/nobody')


class CombinedLibraryTests(unittest.TestCase):
    """The song list shows every location together (official, ADDON\\SONG, StepMania, osu...)."""

    def test_root_labels(self):
        from dance_results.library_service import root_label
        self.assertEqual('', root_label('D:\\Dance v2.0.0\\DATA\\ADDON\\SONG'))
        self.assertEqual('StepMania3.9', root_label('D:\\program\\StepMania3.9\\Songs'))
        self.assertEqual('osu!', root_label('C:\\Users\\u\\AppData\\Local\\osu!\\Songs'))
        self.assertEqual('MySongs', root_label('E:\\MySongs'))
        self.assertEqual('', root_label('official://dance_online/K'))

    def test_every_location_in_one_list(self):
        from dance_results.library_service import LibraryService
        with tempfile.TemporaryDirectory() as temp:
            fixture = GameFixture(Path(temp))
            second = Path(temp) / 'osu!' / 'Songs'
            (fixture.data / 'CACHE' / 'external_song_cache.json').write_bytes(cache_bytes(
                [str(fixture.songs_root), str(second)],
                [(0, '\\Pack\\Song', 'Pack', [{'key': '', 'title': '甲', 'artist': '', 'pack_id': 'a', 'charts': [(2, 5, 100)]}]),
                 (1, '\\Set\\Map', 'Set', [{'key': '', 'title': '乙', 'artist': '', 'pack_id': 'b', 'format': 1, 'charts': [(2, 6, 120)]}])]))
            fixture.sync.run_once()
            service = LibraryService(fixture.database)
            packs = service.packs(None)
            self.assertEqual(3, packs['song_count'])  # 1 official + 2 external from two locations
            # <x>\Songs is named after its parent folder, like StepMania3.9\Songs and osu!\Songs.
            self.assertEqual({('Pack', Path(temp).name), ('Set', 'osu!')}, {(p['name'], p['root_label']) for p in packs['packs']})
            songs = service.songs(None)['songs']
            self.assertEqual({'Silly-Go-Round', '甲', '乙'}, {s['display_title'] for s in songs})
            external = next(s for s in songs if s['display_title'] == '乙')
            self.assertEqual('乙', service.detail(None, external['song_id'])['latest_title'])
            root_ids = {s['root_id'] for s in songs if s['source_type'] == 'custom'}
            self.assertEqual(2, len(root_ids))
            for root_id in root_ids:  # asking for one location still works as before
                self.assertEqual(2, service.packs(root_id)['song_count'])


class DownloadFolderTests(unittest.TestCase):
    def test_only_the_game_song_folder_connect_holds_multiplayer_downloads(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = GameFixture(Path(temp))
            other = Path(temp) / 'StepMania' / 'Songs'
            song = {'key': '', 'title': '曲', 'artist': '', 'pack_id': 'x', 'charts': [(2, 5, 100)]}
            (fixture.data / 'CACHE' / 'external_song_cache.json').write_bytes(cache_bytes(
                [str(fixture.songs_root), str(other)],
                [(0, '\\connect\\Downloaded', 'connect', [song]), (1, '\\connect\\Just A Pack', 'connect', [song])]))
            # A library from before this rule: every 'connect' was typed as downloads.
            fixture.sync.run_once()
            with fixture.db() as db:
                db.execute("UPDATE packs SET pack_type='multiplayer_download'")
                db.commit()
            state = json.loads(fixture.sync.state_path.read_text(encoding='utf-8'))
            state['catalog']['version'] = 1
            fixture.sync.state_path.write_text(json.dumps(state), encoding='utf-8')
            fixture.sync.run_once()
            with fixture.db() as db:
                types = {r['path']: r['pack_type'] for r in db.execute(
                    'SELECT r.path,p.pack_type FROM packs p JOIN library_roots r USING(root_id)')}
        self.assertEqual({str(fixture.songs_root): 'multiplayer_download', str(other): 'normal'}, types)


class LineParsingTests(unittest.TestCase):
    def test_rejects_unknown_versions_and_missing_numbers(self):
        for line, reason in ((dict(official_line(), v=2), '版本'), (dict(official_line(), perfect=-1), 'perfect'),
                             (dict(official_line(), difficulty='extra'), '難度'), (dict(official_line(), at='yesterday'), '時間')):
            with self.subTest(reason=reason), self.assertRaisesRegex(ResultLineError, reason):
                parse_line(json.dumps(line).encode('utf-8'))

    def test_folder_keys_match_the_song_scanner(self):
        self.assertEqual(song_folder_key('connect\\Some Song'), 'connect/some song')
        self.assertNotEqual(song_folder_key('Pack\\Bundle', 'a.gn'), song_folder_key('Pack\\Bundle', 'b.gn'))
        self.assertEqual((1, 'Pack\\Song'), _split_root('C:\\Songs\\Pack\\Song', [(1, 'C:\\Songs'), (2, 'C:\\Other')]))
        self.assertIsNone(_split_root('C:\\Songs', [(1, 'C:\\Songs')]))


class AppPathsTests(unittest.TestCase):
    def test_packaged_exe_keeps_data_next_to_itself(self):
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', 'C:\\Tools\\DanceScore\\DanceScore.exe'):
            self.assertEqual(Path('C:\\Tools\\DanceScore'), app_paths.app_home())
            self.assertEqual(Path('C:\\Tools\\DanceScore\\data\\library.sqlite3'), app_paths.default_database())

    def test_source_checkout_keeps_data_in_the_repo(self):
        self.assertEqual(Path(__file__).resolve().parent.parent, app_paths.app_home())


if __name__ == '__main__':
    unittest.main()

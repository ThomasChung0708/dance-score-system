"""Read-only queries and legacy screenshot lookup for formal play records."""
import copy
import hashlib
import json
from pathlib import Path
import threading
import unicodedata

from .app_paths import legacy_monitor_directory
from .library_service import LibraryError, HISTORY_LAMP_FILTERS, folded, integer, validate_lamp_filter
from .scoring import percentage_display
from .achievements import (
    CHUNK_SIZE,
    comparisons_for_songs,
    empty_comparison,
    progress_for_songs,
)
from .songs import display_title, evidence_titles, record_display_artist
from .play_counts import SONG_ID, DIFFICULTY, JOINS, song_counts, ranked_songs, unbound_record_ids


def normalize_song_search(value):
    """Width/case/spacing-insensitive text, including punctuation variants."""
    return ''.join(
        char for char in folded(value)
        if not char.isspace() and not unicodedata.category(char).startswith('P')
    )


class SubmissionService:
    def __init__(self, library, monitor_directory=None):
        self.library = library
        raw = getattr(monitor_directory, 'directory', monitor_directory)
        self.monitor_directory = legacy_monitor_directory(library.path, raw)
        self._song_search_lock = threading.Lock()
        self._song_search_cache = None

    def _searchable_songs(self):
        # Reuse the library's display names and DB/WAL stamp. Normalize once per
        # catalog change, without loading per-song progress or review evidence.
        with self._song_search_lock:
            stamp = self.library._stamp()
            if self._song_search_cache and self._song_search_cache[0] == stamp:
                return self._song_search_cache[1]
            catalog = self.library._catalog(None)
            with self.library.open() as library:
                db = library.connection
                artists = {row['song_id']: [row['artist']] if row['artist'] else []
                           for row in db.execute('SELECT song_id,artist FROM songs')}
                for row in db.execute(
                    "SELECT song_id,COALESCE(NULLIF(saved_artist,''),"
                    "json_extract(payload_json,'$.artist')) AS artist "
                    'FROM song_sources ORDER BY source_id'
                ):
                    if row['artist']:
                        artists.setdefault(row['song_id'], []).append(row['artist'])
                played = {row[0] for row in db.execute(
                    'SELECT DISTINCT ' + SONG_ID + JOINS
                )}
            rows = []
            for song in catalog:
                song_artists = artists.get(song['song_id'], [])
                artist = ' / '.join(dict.fromkeys(song_artists))
                rows.append(dict(
                    song_id=song['song_id'], title=song['display_title'], artist=artist,
                    source_type=song['source_type'], pack_name=song['pack_name'],
                    relative_folder=song['relative_folder'],
                    _title=normalize_song_search(song['display_title']),
                    _titles=[normalize_song_search(t) for t in song['_title_candidates']],
                    _artists=[normalize_song_search(a) for a in song_artists],
                    _played=song['song_id'] in played,
                ))
            self._song_search_cache = (stamp, rows)
            return rows

    def song_search(self, query='', *, limit=20, song_id=None):
        """Small ranked catalog suggestions; song_id resolves history deep links.

        Empty queries return no suggestions. Title exact/prefix/substring matches
        precede artist matches, with recorded songs preferred within each rank.
        """
        integer(limit, '搜尋筆數', 1)
        if limit > 100:
            raise LibraryError('搜尋最多 100 首。')
        if not isinstance(query, str) or len(query) > 500:
            raise LibraryError('搜尋文字過長。')
        if song_id is not None:
            integer(song_id, 'Song ID', 1)
        q = normalize_song_search(query)
        if not q and song_id is None:
            return dict(songs=[], limit=limit)

        def rank(value):
            if value == q:
                return 0
            if value.startswith(q):
                return 1
            return 2 if q in value else 6

        matches = []
        for song in self._searchable_songs():
            if song_id is not None:
                if song['song_id'] == song_id:
                    matches.append((0, song))
                continue
            priority = min(min(rank(t) for t in song['_titles']),
                           min((rank(a) + 3 for a in song['_artists']), default=9))
            if priority < 6:
                matches.append((priority, song))
        if song_id is not None and not matches:
            raise LibraryError('找不到歌曲。', 404)
        matches.sort(key=lambda item: (
            item[0], not item[1]['_played'], item[1]['_title'], item[1]['song_id']
        ))
        return dict(songs=[
            {key: value for key, value in song.items() if not key.startswith('_')}
            for _, song in matches[:limit]
        ], limit=limit)

    @staticmethod
    def _update_summary_from_row(row):
        from .performance import update_summary

        raw_feedback = row['feedback_json']
        fb = json.loads(raw_feedback) if isinstance(raw_feedback, str) else None
        return update_summary(
            {'ex_score': row['ex_score'], 'lamp_status': row['lamp_status']},
            fb,
            eligible=bool(row['eligible']),
        )

    @staticmethod
    def _update_summary(db, record_id):
        """Use the saved evidence and EX eligibility without loading full details."""
        from .bests_policy import VERIFIED_EX
        from .performance import update_summary

        row = db.execute(
            'SELECT r.ex_score,r.lamp_status,r.evidence_json,('
            + VERIFIED_EX + ') AS eligible FROM play_records r WHERE r.record_id=?',
            (record_id,),
        ).fetchone()
        if row is None:
            raise LibraryError('找不到成績。', 404)
        record = dict(row)
        evidence = json.loads(record.pop('evidence_json'))
        return update_summary(
            record, evidence.get('achievement_feedback'), eligible=bool(record['eligible']),
        )

    @staticmethod
    def _records(db, record_ids, *, include_evidence=True):
        if not record_ids:
            return []
        from .bests_policy import VERIFIED_EX
        from .performance import score_status, update_summary

        identity = SONG_ID
        raw_by_id = {}
        unique_ids = list(dict.fromkeys(record_ids))
        for start in range(0, len(unique_ids), CHUNK_SIZE):
            batch = unique_ids[start:start + CHUNK_SIZE]
            marks = ','.join('?' for _ in batch)
            for row in db.execute(
                'SELECT r.*,'
                + identity
                + ' AS bound_song_id,COALESCE(d.difficulty,ps.local_difficulty) AS difficulty,'
                's.saved_title,s.latest_title,s.relative_folder,s.source_type,'
                'p.name AS pack_name,ps.player_name,ps.play_mode,ps.display_song_title,'
                '(' + VERIFIED_EX + ') AS verified_ex_eligible '
                'FROM play_records r JOIN play_sessions ps ON ps.session_id=r.session_id '
                'LEFT JOIN game_difficulties d ON d.difficulty_id=r.difficulty_id '
                'LEFT JOIN songs s ON s.song_id=' + identity
                + ' LEFT JOIN packs p ON p.pack_id=s.pack_id '
                'WHERE r.record_id IN (' + marks + ')',
                batch,
            ):
                raw_by_id[row['record_id']] = dict(row)

        prepared = []
        needed_song_ids = set()
        title_song_ids = set()
        for record_id in record_ids:
            raw = raw_by_id.get(record_id)
            if raw is None:
                raise LibraryError('找不到成績。', 404)
            result = dict(raw)
            verified_ex = bool(result.pop('verified_ex_eligible'))
            evidence = json.loads(result.pop('evidence_json'))
            bound_song_id = result.pop('bound_song_id')
            display_song_title = result.pop('display_song_title')
            result.pop('saved_title', None)
            result.pop('latest_title', None)
            snapshot = evidence.get('song') or {}
            saved_title = snapshot.get('saved_title')
            title_song_id = snapshot.get('song_id') or bound_song_id
            if bound_song_id is not None:
                needed_song_ids.add(bound_song_id)
            if not (isinstance(saved_title, str) and saved_title.strip()) and title_song_id is not None:
                needed_song_ids.add(title_song_id)
                title_song_ids.add(title_song_id)
            prepared.append((result, evidence, verified_ex, bound_song_id, display_song_title, title_song_id))

        songs_by_id = {}
        sorted_song_ids = sorted(needed_song_ids)
        for start in range(0, len(sorted_song_ids), CHUNK_SIZE):
            batch = sorted_song_ids[start:start + CHUNK_SIZE]
            marks = ','.join('?' for _ in batch)
            for row in db.execute('SELECT * FROM songs WHERE song_id IN (' + marks + ')', batch):
                songs_by_id[row['song_id']] = dict(row)

        def _nonempty(value):
            return value.strip() if isinstance(value, str) else ''

        untitled_song_ids = sorted(
            sid
            for sid in title_song_ids
            if sid in songs_by_id
            and not any(_nonempty(songs_by_id[sid].get(key)) for key in ('saved_title', 'latest_title', 'title'))
        )
        sources_by_song_id = {}
        for start in range(0, len(untitled_song_ids), CHUNK_SIZE):
            batch = untitled_song_ids[start:start + CHUNK_SIZE]
            marks = ','.join('?' for _ in batch)
            for row in db.execute(
                'SELECT song_id,format,saved_title,payload_json FROM song_sources '
                'WHERE song_id IN (' + marks + ') ORDER BY song_id,source_id',
                batch,
            ):
                sources_by_song_id.setdefault(row['song_id'], []).append(dict(row))

        comp_song_ids = set()
        for _, _, _, bound_song_id, _, _ in prepared:
            if bound_song_id in songs_by_id:
                comp_song_ids.add(bound_song_id)
        comparisons = comparisons_for_songs(db, comp_song_ids)

        records = []
        for result, evidence, verified_ex, bound_song_id, display_song_title, title_song_id in prepared:
            result['song_id'] = bound_song_id if bound_song_id in songs_by_id else None
            snapshot = evidence.get('song') or {}
            if _nonempty(snapshot.get('saved_title')):
                result['title'] = _nonempty(snapshot['saved_title'])
            else:
                observed = (display_song_title, *evidence_titles(evidence))
                title_song = songs_by_id.get(title_song_id) if title_song_id is not None else None
                catalog_title = (
                    display_title(title_song, sources_by_song_id.get(title_song_id, ()), observed_titles=observed)
                    if title_song is not None
                    else None
                )
                result['title'] = (
                    catalog_title
                    or display_title(snapshot or None, observed_titles=observed)
                    or _nonempty(display_song_title)
                    or next((t for t in evidence_titles(evidence) if _nonempty(t)), None)
                    or _nonempty((evidence.get('values') or {}).get('title'))
                    or '歌曲待確認'
                )
            result['artist'] = record_display_artist(evidence)
            for key in ('pack_name', 'source_type'):
                if key in snapshot:
                    result[key] = snapshot[key]
            if snapshot.get('relative_folder') is not None:
                result['relative_folder'] = snapshot['relative_folder']
            if (evidence.get('values') or {}).get('difficulty'):
                result['difficulty'] = evidence['values']['difficulty']
            result['display'] = (
                f"MAX -{result['max_difference']}"
                if result.get('max_difference') is not None and result['max_difference'] <= 150
                else percentage_display(result['ex_score'], result['max_score'])
            )
            result['max_policy'] = evidence.get('scoring_version')
            result['comparison'] = evidence.get('comparison')
            result['lamp_verification'] = evidence.get('lamp_verification')
            result['max_label'] = (
                '本系統自訂 MAX' if result['max_policy'] == 'custom-judged-v1' else '歷史／另行驗證 MAX'
            )
            result['max_status'] = (
                'confirmed' if evidence.get('max_basis_verification', {}).get('verified') else 'legacy_basis_unreviewed'
            ) if result['max_score'] is not None else 'unconfirmed'
            result['note_sources'] = evidence.get('note_sources', {})
            result['max_basis_notes'] = evidence.get('note_sources', {}).get('max_basis_notes')
            result['catalog_total_notes'] = result['note_sources'].get(
                'catalog_total_notes', result['note_sources'].get('database_total_notes')
            )
            result['judged_total'] = (
                sum(result[k] for k in ('perfect', 'cool', 'bad', 'miss'))
                if all(type(result[k]) is int for k in ('perfect', 'cool', 'bad', 'miss'))
                else None
            )
            comp_key = (result.get('song_id'), result.get('difficulty'))
            current_comparison = copy.deepcopy(comparisons.get(comp_key) or empty_comparison())
            result['comparison_at_submission'] = result.get('comparison')
            result['comparison'] = current_comparison
            result['achievement_feedback'] = evidence.get('achievement_feedback')
            result['warnings'] = evidence.get('warnings', [])
            result['full_notes_source'] = evidence.get('full_notes_source')
            if evidence.get('notes_source') == 'result_screen_judged_sum':
                result['storage_notes_source'] = result['notes_source']
                result['notes_source'] = evidence['notes_source']
            result['note_exception'] = evidence.get('note_exception')
            result['lamp_pending'] = result['lamp_status'] is None
            result['played_at_source'] = evidence.get('played_at_source')
            result['played_at_verified'] = bool(result['played_at_source'])
            result['update_summary'] = update_summary(
                result, evidence.get('achievement_feedback'), eligible=verified_ex,
            )
            result['score_status'] = score_status(result)
            if include_evidence:
                result['evidence'] = evidence
            records.append(result)
        return records

    @staticmethod
    def _record(db, record_id, *, include_evidence=True):
        return SubmissionService._records(db, [record_id], include_evidence=include_evidence)[0]

    def history(
        self, *, song_id=None, difficulty=None, player_name=None, offset=0,
        limit=60, order='desc', lamp='', title=None, artist=None, hide_no_update=False,
    ):
        validate_lamp_filter(lamp, HISTORY_LAMP_FILTERS)
        integer(offset, '起點')
        integer(limit, '筆數', 1)
        if limit > 100:
            raise LibraryError('每頁最多100筆。')
        if order not in ('asc', 'desc'):
            raise LibraryError('遊玩時間排序不正確。')
        if song_id is not None:
            integer(song_id, 'Song ID', 1)
        if difficulty is not None and difficulty not in ('EASY', 'NORMAL', 'HARD'):
            raise LibraryError('難度不正確。')
        if player_name is not None and (not isinstance(player_name, str) or len(player_name) > 64):
            raise LibraryError('暱稱不正確。')
        where = []
        args = []
        for value in (title, artist):
            if value is not None and (not isinstance(value, str) or len(value) > 500):
                raise LibraryError('歌曲篩選文字過長。')
        for sql, value in [(SONG_ID + '=?', song_id), (DIFFICULTY + '=?', difficulty), ('p.player_name=?', player_name)]:
            if value is not None:
                where.append(sql)
                args.append(value)
        if lamp:
            where.append('r.lamp_status=?')
            args.append(lamp)
        joins = JOINS
        with self.library.open() as library:
            db = library.connection
            title_count = None
            unbound_set = None
            if title is not None:
                unbound_ids = unbound_record_ids(db, title, artist)
                title_count = len(unbound_ids)
                unbound_set = set(unbound_ids)
            suffix = (' WHERE ' + ' AND '.join(where)) if where else ''
            order_sql = ' ORDER BY julianday(r.played_at) ' + order + ',r.record_id ' + order
            if unbound_set is not None and not unbound_set:
                ids = []
            elif hide_no_update:
                from .bests_policy import VERIFIED_EX

                ids = []
                for row in db.execute(
                    'SELECT r.record_id,r.ex_score,r.lamp_status,'
                    "CASE WHEN json_type(r.evidence_json,'$.achievement_feedback')='object' "
                    "THEN json_extract(r.evidence_json,'$.achievement_feedback') END AS feedback_json,"
                    '(' + VERIFIED_EX + ') AS eligible'
                    + joins
                    + suffix
                    + order_sql,
                    args,
                ):
                    if unbound_set is not None and row['record_id'] not in unbound_set:
                        continue
                    if self._update_summary_from_row(row)['kind'] != 'NO_UPDATE':
                        ids.append(row['record_id'])
            else:
                ids = [
                    r[0]
                    for r in db.execute('SELECT r.record_id' + joins + suffix + order_sql, args)
                    if unbound_set is None or r[0] in unbound_set
                ]
            count = len(ids)
            ids = ids[offset:offset + limit]
            records = self._records(db, ids, include_evidence=False)
            bests = []
            if song_id is not None:
                bests = [
                    dict(r)
                    for r in db.execute(
                        'SELECT * FROM difficulty_bests WHERE song_id=?'
                        + (' AND difficulty=?' if difficulty else '')
                        + ' ORDER BY difficulty_id',
                        (song_id, difficulty) if difficulty else (song_id,),
                    )
                ]
                progress = progress_for_songs(db, [song_id])[song_id]
                known = {item['difficulty'] for item in bests}
                for p in progress:
                    if p['difficulty'] not in known and p['record_count'] and (difficulty is None or difficulty == p['difficulty']):
                        bests.append(
                            dict(
                                difficulty_id=None,
                                song_id=song_id,
                                difficulty=p['difficulty'],
                                highest_ex_score=p['best_ex_score'],
                                best_clear_lamp=p['best_lamp'],
                            )
                        )
                for item in bests:
                    p = next(x for x in progress if x['difficulty'] == item['difficulty'])
                    item.update(
                        comparison_paused=p.get('comparison_paused', False),
                        my_best_score=p['best_score_record'],
                        best_lamp_record=p['best_lamp_record'],
                        comparison_scope=p.get('comparison_scope'),
                    )
            counts = song_counts(db, song_id) if song_id is not None else dict(
                play_count=title_count, play_counts={},
            )
            return dict(records=records, total=count, offset=offset, limit=limit, bests=bests, **counts)

    def top_plays(self, limit=30):
        integer(limit, '筆數', 1)
        if limit > 100:
            raise LibraryError('最多 100 首。')
        with self.library.open() as library:
            rows = ranked_songs(library.connection)
        return dict(songs=rows[:limit], total=len(rows), limit=limit)

    def progress_history(self,*,song_id,difficulty=None,offset=0,limit=20,order='desc'):
        integer(song_id,'Song ID',1)
        with self.library.open() as library:
            if not library.connection.execute('SELECT 1 FROM songs WHERE song_id=?',(song_id,)).fetchone():
                raise LibraryError('找不到歌曲。',404)
        result=self.history(song_id=song_id,difficulty=difficulty,offset=offset,limit=limit,order=order)
        result.update(song_id=song_id,difficulty=difficulty,order=order,
                      event_source='immutable_play_record.achievement_feedback',reconstructed_events=False)
        return result

    def detail(self,record_id):
        integer(record_id,'Record ID',1)
        with self.library.open() as library:return self._record(library.connection,record_id)

    def image(self, record_id):
        record = self.detail(record_id)
        if str(record.get('review_id') or '').startswith('game-log:'):
            raise LibraryError('這筆成績來自遊戲的成績紀錄檔（results.jsonl），沒有結算截圖。', 404)
        path = Path(record['screenshot_path'] or '')
        allowed = (self.monitor_directory / 'sessions').resolve()
        if (
            not path.is_absolute()
            or not path.resolve().is_relative_to(allowed)
            or path.is_symlink()
            or path.parent.is_symlink()
        ):
            raise LibraryError('結算原圖目前不在已登錄的監控目錄。', 404)
        try:
            data = path.read_bytes()
        except OSError:
            raise LibraryError('原圖目前不存在；歷史成績仍保留。', 404)
        if hashlib.sha256(data).hexdigest() != record['screenshot_sha256']:
            raise LibraryError('原圖指紋已變更，保留歷史紀錄。', 409)
        return data

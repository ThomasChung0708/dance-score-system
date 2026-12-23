"""Read-only local catalog + verified chart bests for client-side rival comparison."""
from __future__ import annotations

from datetime import datetime, timezone

from .bests_policy import LAMP_ELIGIBLE, SCORE_ELIGIBLE
from .play_counts import DIFFICULTY, JOINS, LAMP_RANK, SONG_ID
from .songs import display_title

VALID_DIFFICULTIES = ('EASY', 'NORMAL', 'HARD')
_DIFFICULTY_ORDER = {'EASY': 0, 'NORMAL': 1, 'HARD': 2}


def _positive_int(value) -> int | None:
    return value if type(value) is int and value > 0 else None


def _nonnegative_int(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def rival_catalog(service) -> dict:
    """Return every local catalog chart with identity fields and verified bests."""
    with service.open() as library:
        db = library.connection

        source_rows: dict[int, list[dict]] = {}
        source_artists: dict[int, list[str]] = {}
        for row in db.execute(
            'SELECT song_id, format, saved_title, '
            "COALESCE(NULLIF(saved_artist, ''), json_extract(payload_json, '$.artist')) AS artist, "
            "json_extract(payload_json, '$.title') AS title "
            'FROM song_sources ORDER BY source_id'
        ):
            sid = row['song_id']
            source_rows.setdefault(sid, []).append({
                'format': row['format'],
                'saved_title': row['saved_title'],
                'title': row['title'],
            })
            if row['artist']:
                source_artists.setdefault(sid, []).append(row['artist'])

        songs: dict[int, dict] = {}
        for row in db.execute(
            'SELECT s.song_id, s.source_type, s.saved_title, s.latest_title, '
            's.artist, s.relative_folder, s.folder_name, s.payload_json, '
            'p.name AS pack_name, o.gn AS official_gn, '
            "json_extract(s.payload_json, '$.game_cache.pack_id') AS external_pack_id "
            'FROM songs s '
            'LEFT JOIN packs p ON p.pack_id = s.pack_id '
            'LEFT JOIN official_song_sources o ON o.song_id = s.song_id'
        ):
            song = dict(row)
            sid = song['song_id']
            title = display_title(song, source_rows.get(sid, ()))
            artists = source_artists.get(sid, []) if song['source_type'] != 'official' else []
            artist = ' / '.join(dict.fromkeys(artists)) or song.get('artist') or ''
            songs[sid] = {
                'song_id': sid,
                'title': title or f'Song #{sid}',
                'artist': artist,
                'source_type': song['source_type'] or 'custom',
                'official_gn': str(song['official_gn']) if song['source_type'] == 'official' and song['official_gn'] else '',
                'external_pack_id': str(song['external_pack_id']) if song['source_type'] != 'official' and song['external_pack_id'] else '',
                'pack_name': song['pack_name'] or '',
                'relative_folder': song['relative_folder'] or '',
            }

        bests: dict[tuple[int, str], dict] = {}
        record_pack_ids: dict[int, str] = {}
        for row in db.execute(
            'SELECT ' + SONG_ID + ' AS song_id, ' + DIFFICULTY + ' AS difficulty, '
            'r.record_id, r.completion_status, r.lamp_status, r.ex_score, '
            'r.total_notes, r.perfect, r.cool, r.bad, r.miss, r.game_level, '
            'r.match_status, '
            '(' + LAMP_ELIGIBLE + ') IS 1 AS lamp_ok, '
            '(' + SCORE_ELIGIBLE + ') IS 1 AS score_ok, '
            "json_extract(r.evidence_json, '$.comparison.eligible') AS comp_eligible, "
            "json_extract(r.evidence_json, '$.game_result.song.packId') AS pack_id"
            + JOINS
            + ' ORDER BY r.record_id DESC'
        ):
            sid = row['song_id']
            if sid not in songs:
                continue
            pack_id = row['pack_id']
            if isinstance(pack_id, str) and pack_id and sid not in record_pack_ids:
                record_pack_ids[sid] = pack_id
            diff = row['difficulty']
            if diff not in _DIFFICULTY_ORDER:
                continue

            entry = bests.setdefault((sid, diff), {
                'best_lamp': 'UNPLAYED',
                'best_ex_score': None,
                'completed_notes': set(),
                'any_notes': set(),
                'comparison_paused': False,
                'game_level': None,
            })

            if row['game_level'] is not None and entry['game_level'] is None:
                lvl = _positive_int(row['game_level'])
                if lvl is not None:
                    entry['game_level'] = lvl

            if row['match_status'] == 'confirmed':
                if row['comp_eligible'] == 0:
                    entry['comparison_paused'] = True
                rec_notes = _positive_int(row['total_notes'])
                if row['completion_status'] == 'COMPLETED':
                    counts = (row['perfect'], row['cool'], row['bad'], row['miss'])
                    judged = sum(counts) if all(type(n) is int and n >= 0 for n in counts) else None
                    observed = rec_notes or (judged if judged and judged > 0 else None)
                    if observed is not None:
                        entry['completed_notes'].add(observed)
                        entry['any_notes'].add(observed)
                elif rec_notes is not None:
                    entry['any_notes'].add(rec_notes)

            if row['lamp_ok'] and LAMP_RANK.get(row['lamp_status'], 0) > LAMP_RANK[entry['best_lamp']]:
                entry['best_lamp'] = row['lamp_status']

            if (
                row['score_ok']
                and row['completion_status'] == 'COMPLETED'
                and _nonnegative_int(row['ex_score']) is not None
            ):
                ex = row['ex_score']
                if entry['best_ex_score'] is None or ex > entry['best_ex_score']:
                    entry['best_ex_score'] = ex

        for sid, pack_id in record_pack_ids.items():
            song = songs[sid]
            if song['source_type'] != 'official' and not song['external_pack_id']:
                song['external_pack_id'] = pack_id

        charts: list[dict] = []
        seen_keys: set[tuple[int, str]] = set()
        for row in db.execute(
            'SELECT song_id, difficulty, game_level, total_notes '
            'FROM game_difficulties '
            "WHERE difficulty IN ('EASY', 'NORMAL', 'HARD') "
            'ORDER BY song_id, '
            "CASE difficulty WHEN 'EASY' THEN 0 WHEN 'NORMAL' THEN 1 ELSE 2 END"
        ):
            sid = row['song_id']
            if sid not in songs:
                continue
            diff = row['difficulty']
            key = (sid, diff)
            seen_keys.add(key)
            song = songs[sid]
            best = bests.get(key)
            catalog_notes = _positive_int(row['total_notes'])
            game_level = _positive_int(row['game_level'])

            if best is None:
                charts.append({
                    **song,
                    'difficulty': diff,
                    'game_level': game_level,
                    'total_notes': catalog_notes,
                    'best_lamp': 'UNPLAYED',
                    'best_ex_score': None,
                    'comparison_paused': False,
                })
                continue

            paused = best['comparison_paused'] or len(best['completed_notes']) > 1
            if len(best['completed_notes']) == 1:
                resolved_notes = next(iter(best['completed_notes']))
            elif len(best['any_notes']) == 1:
                resolved_notes = next(iter(best['any_notes']))
            else:
                resolved_notes = catalog_notes

            charts.append({
                **song,
                'difficulty': diff,
                'game_level': game_level if game_level is not None else best['game_level'],
                'total_notes': resolved_notes,
                'best_lamp': best['best_lamp'],
                'best_ex_score': best['best_ex_score'] if not paused else None,
                'comparison_paused': paused,
            })

        # Also include played charts bound directly via play_records.song_id without a game_difficulties row.
        for (sid, diff), best in sorted(bests.items(), key=lambda item: (item[0][0], _DIFFICULTY_ORDER[item[0][1]])):
            if (sid, diff) in seen_keys:
                continue
            song = songs[sid]
            paused = best['comparison_paused'] or len(best['completed_notes']) > 1
            if len(best['completed_notes']) == 1:
                resolved_notes = next(iter(best['completed_notes']))
            elif len(best['any_notes']) == 1:
                resolved_notes = next(iter(best['any_notes']))
            else:
                resolved_notes = None
            charts.append({
                **song,
                'difficulty': diff,
                'game_level': best['game_level'],
                'total_notes': resolved_notes,
                'best_lamp': best['best_lamp'],
                'best_ex_score': best['best_ex_score'] if not paused else None,
                'comparison_paused': paused,
            })

    return {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'chart_count': len(charts),
        'charts': charts,
    }

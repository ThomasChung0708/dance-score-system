"""Read-only personal statistics aggregated from saved scores and catalog charts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .bests_policy import LAMP_ELIGIBLE, SCORE_ELIGIBLE, TIME_ORDER
from .play_counts import DIFFICULTY, JOINS, LAMP_RANK, SONG_ID
from .songs import catalog_display_title

LAMP_KEYS = ('ACP', 'AC', 'CLEAR', 'FAILED', 'UNPLAYED')
CLEARED_LAMPS = frozenset({'ACP', 'AC', 'CLEAR'})
PRIMARY_SOURCES = ('official', 'custom')
RECENT_DAYS_WINDOW = 14
# Measured on the real library (626 plays, 2026-10-23..12-20): sessions plateau
# between 20 and 45 minute gaps (66 -> 61 sessions); the median gap is 4.1 minutes.
SESSION_GAP_MINUTES = 30
# A play day starts at 05:00 local time. Real library: local midnight split 7 of 62
# sessions (UTC dates split 1); a 05:00 start splits none (no plays 04:00-07:59).
DAY_START = timedelta(hours=5)
RECENT_SESSIONS = 5
# "Close" = at most 5 mistakes away. Real library: 154 of 345 CLEAR charts have a
# best of <=5 BAD+MISS (almost AC) and 69 of 149 AC charts <=5 COOL (almost ACP).
# 593 of 625 scores (94.9%) already beat IIDX AAA, so a percentage target says nothing.
NEAR_LIMIT = 5
LIST_LIMIT = 10


def _empty_lamps() -> dict[str, int]:
    return {lamp: 0 for lamp in LAMP_KEYS}


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator * 100.0 / denominator, 1)


def _new_bucket() -> dict:
    return {
        'total_charts': 0,
        'played_charts': 0,
        'cleared_charts': 0,
        'lamps': _empty_lamps(),
    }


def _record_chart(bucket: dict, lamp: str) -> None:
    normalized = lamp if lamp in bucket['lamps'] else 'UNPLAYED'
    bucket['total_charts'] += 1
    bucket['lamps'][normalized] += 1
    if normalized != 'UNPLAYED':
        bucket['played_charts'] += 1
    if normalized in CLEARED_LAMPS:
        bucket['cleared_charts'] += 1


def _finalize_bucket(bucket: dict) -> dict:
    total_charts = bucket['total_charts']
    played_charts = bucket['played_charts']
    cleared_charts = bucket['cleared_charts']
    return {
        'total_charts': total_charts,
        'played_charts': played_charts,
        'cleared_charts': cleared_charts,
        'clear_rate': _rate(cleared_charts, played_charts),
        'total_clear_rate': _rate(cleared_charts, total_charts),
        'lamps': dict(bucket['lamps']),
    }


def _local_time(timestamp: str | None, tz=None):
    """Aware local datetime; tz=None means this computer's zone (the browser is on loopback)."""
    if not isinstance(timestamp, str) or not timestamp.strip():
        return None
    try:
        parsed = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(tz)


def _new_window(start: datetime) -> dict:
    return {'start': start, 'end': start, 'plays': 0, 'charts': {}}


def _track(window: dict, key, before: dict, after: dict) -> None:
    entry = window['charts'].setdefault(key, {'before': dict(before)})
    entry['after'] = dict(after)


def _window_summary(window: dict, charts: dict) -> dict:
    new_lamps = []
    improvements = []
    for key, change in window['charts'].items():
        before, after = change['before'], change['after']
        info = charts[key]['info']
        if (LAMP_RANK[after['lamp']] > LAMP_RANK[before['lamp']]
                and LAMP_RANK[after['lamp']] >= LAMP_RANK['CLEAR']):
            new_lamps.append({**info, 'from_lamp': before['lamp'], 'lamp': after['lamp']})
        if before['ex'] is not None and after['ex'] is not None and after['ex'] > before['ex']:
            improvements.append({
                **info, 'from_ex': before['ex'], 'ex_score': after['ex'], 'gain': after['ex'] - before['ex'],
            })
    new_lamps.sort(key=lambda item: (-LAMP_RANK[item['lamp']], -(item['game_level'] or 0)))
    improvements.sort(key=lambda item: -item['gain'])
    return {
        'start': window['start'].isoformat() if window['start'] else None,
        'end': window['end'].isoformat() if window['end'] else None,
        'plays': window['plays'],
        'new_lamp_count': len(new_lamps),
        'new_lamps': new_lamps[:LIST_LIMIT],
        'improvement_count': len(improvements),
        'improvements': improvements[:LIST_LIMIT],
    }


def _targets(charts: dict, lamp: str, field: str) -> dict:
    near = [
        {**chart['info'], 'lamp': lamp, 'gap': chart[field]}
        for chart in charts.values()
        if chart['now']['lamp'] == lamp and chart[field] is not None and chart[field] <= NEAR_LIMIT
    ]
    near.sort(key=lambda item: (item['gap'], -(item['game_level'] or 0)))
    return {'limit': NEAR_LIMIT, 'count': len(near), 'charts': near[:LIST_LIMIT]}


def personal_stats(service, *, now: datetime | None = None, tz=None) -> dict:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    today = (current.astimezone(tz) - DAY_START).date()
    start_day = today - timedelta(days=RECENT_DAYS_WINDOW - 1)
    recent_by_day = {
        (start_day + timedelta(days=offset)).isoformat(): {'plays': 0, 'cleared': 0}
        for offset in range(RECENT_DAYS_WINDOW)
    }

    overall_charts = _new_bucket()
    source_songs: dict[str, int] = {source: 0 for source in PRIMARY_SOURCES}
    source_played_songs: dict[str, set[int]] = {source: set() for source in PRIMARY_SOURCES}
    source_plays: dict[str, int] = {source: 0 for source in PRIMARY_SOURCES}
    source_charts: dict[str, dict] = {source: _new_bucket() for source in PRIMARY_SOURCES}
    level_buckets: dict[int | None, dict] = {}
    level_source_buckets: dict[int | None, dict[str, dict]] = {}

    with service.open() as library:
        db = library.connection
        song_sources: dict[int, str] = {}
        for row in db.execute('SELECT song_id, source_type FROM songs'):
            source_type = row['source_type'] if row['source_type'] in ('official', 'custom', 'unknown') else 'unknown'
            song_sources[row['song_id']] = source_type
            source_songs[source_type] = source_songs.get(source_type, 0) + 1
            if source_type not in source_charts:
                source_charts[source_type] = _new_bucket()
                source_played_songs[source_type] = set()
                source_plays[source_type] = 0

        for row in db.execute(
            'SELECT b.song_id, b.difficulty, b.best_clear_lamp, '
            's.source_type, gd.game_level '
            'FROM difficulty_bests b '
            'JOIN songs s ON s.song_id = b.song_id '
            'LEFT JOIN game_difficulties gd ON gd.difficulty_id = b.difficulty_id'
        ):
            source_type = row['source_type'] if row['source_type'] in source_charts else 'unknown'
            lamp = row['best_clear_lamp'] or 'UNPLAYED'
            level = row['game_level'] if isinstance(row['game_level'], int) else None

            _record_chart(overall_charts, lamp)
            if source_type not in source_charts:
                source_charts[source_type] = _new_bucket()
                source_played_songs[source_type] = set()
                source_plays[source_type] = 0
                source_songs.setdefault(source_type, 0)
            _record_chart(source_charts[source_type], lamp)

            if level not in level_buckets:
                level_buckets[level] = _new_bucket()
                level_source_buckets[level] = {source: _new_bucket() for source in PRIMARY_SOURCES}
            _record_chart(level_buckets[level], lamp)
            by_source = level_source_buckets[level]
            if source_type not in by_source:
                by_source[source_type] = _new_bucket()
            _record_chart(by_source[source_type], lamp)

        catalog = {row['song_id']: row for row in db.execute('SELECT * FROM songs')}
        titles: dict[int, str | None] = {}
        charts: dict = {}
        today_window = _new_window(None)
        sessions: list[dict] = []
        session_gap = timedelta(minutes=SESSION_GAP_MINUTES)

        total_plays = 0
        all_played_songs: set[int] = set()
        for row in db.execute(
            'SELECT ' + SONG_ID + ' AS song_id, ' + DIFFICULTY + ' AS difficulty, '
            'r.played_at, r.completion_status, r.lamp_status, r.ex_score, r.cool, r.bad, r.miss, '
            'COALESCE(d.game_level, r.game_level) AS game_level, '
            '(' + LAMP_ELIGIBLE + ') IS 1 AS lamp_ok, (' + SCORE_ELIGIBLE + ') IS 1 AS score_ok, '
            'p.source_type AS session_source_type' + JOINS + ' ORDER BY ' + TIME_ORDER
        ):
            total_plays += 1
            sid = row['song_id']
            source_type = song_sources.get(sid) or row['session_source_type'] or 'unknown'
            if sid is not None and sid in song_sources:
                all_played_songs.add(sid)
                source_played_songs.setdefault(source_type, set()).add(sid)
            if source_type in source_plays:
                source_plays[source_type] += 1

            played = _local_time(row['played_at'], tz)
            played_day = (played - DAY_START).date() if played is not None else None
            if played_day is not None and start_day <= played_day <= today:
                entry = recent_by_day[played_day.isoformat()]
                entry['plays'] += 1
                if row['lamp_status'] in CLEARED_LAMPS or row['completion_status'] == 'COMPLETED':
                    entry['cleared'] += 1

            windows = []
            if played is not None:
                if not sessions or played - sessions[-1]['end'] > session_gap:
                    sessions.append(_new_window(played))
                    del sessions[:-RECENT_SESSIONS]
                windows.append(sessions[-1])
                if played_day == today:
                    windows.append(today_window)
                for window in windows:
                    window['plays'] += 1
                    window['start'] = window['start'] or played
                    window['end'] = played

            # shortcut: plays not bound to a catalog song only count as plays, not lamp/EX changes.
            if sid not in catalog:
                continue
            key = (sid, row['difficulty'])
            chart = charts.get(key)
            if chart is None:
                if sid not in titles:
                    titles[sid] = catalog_display_title(db, catalog[sid])
                chart = charts[key] = {
                    'info': {
                        'song_id': sid,
                        'title': titles[sid],
                        'difficulty': row['difficulty'],
                        'game_level': row['game_level'] if isinstance(row['game_level'], int) else None,
                    },
                    'now': {'lamp': 'UNPLAYED', 'ex': None},
                    'least_misses': None,
                    'least_cools': None,
                }
            before = chart['now']
            after = dict(before)
            if row['lamp_ok']:
                if LAMP_RANK.get(row['lamp_status'], 0) > LAMP_RANK[after['lamp']]:
                    after['lamp'] = row['lamp_status']
                if row['lamp_status'] in CLEARED_LAMPS and isinstance(row['bad'], int) and isinstance(row['miss'], int):
                    misses = row['bad'] + row['miss']
                    chart['least_misses'] = min(misses, chart['least_misses'] if chart['least_misses'] is not None else misses)
                if row['lamp_status'] in ('AC', 'ACP') and isinstance(row['cool'], int):
                    cools = row['cool']
                    chart['least_cools'] = min(cools, chart['least_cools'] if chart['least_cools'] is not None else cools)
            if row['score_ok'] and isinstance(row['ex_score'], int):
                after['ex'] = max(row['ex_score'], after['ex'] if after['ex'] is not None else row['ex_score'])
            chart['now'] = after
            for window in windows:
                _track(window, key, before, after)

    overall = {
        'total_songs': len(song_sources),
        'played_songs': len(all_played_songs),
        **_finalize_bucket(overall_charts),
        'total_plays': total_plays,
    }

    by_source_type = {}
    ordered_sources = list(PRIMARY_SOURCES) + [
        source for source in sorted(source_charts) if source not in PRIMARY_SOURCES and source_songs.get(source, 0) > 0
    ]
    for source in ordered_sources:
        by_source_type[source] = {
            'source_type': source,
            'songs': source_songs.get(source, 0),
            'played_songs': len(source_played_songs.get(source, set())),
            **_finalize_bucket(source_charts[source]),
            'total_plays': source_plays.get(source, 0),
        }

    by_level = []
    for level in sorted(level_buckets, key=lambda value: (value is None, value if value is not None else 0)):
        level_sources = {
            source: _finalize_bucket(level_source_buckets[level][source])
            for source in PRIMARY_SOURCES
        }
        by_level.append({
            'game_level': level,
            **_finalize_bucket(level_buckets[level]),
            'by_source_type': level_sources,
        })

    recent_days = [
        {'date': day, 'plays': counts['plays'], 'cleared': counts['cleared']}
        for day, counts in recent_by_day.items()
    ]
    recent_total = sum(day['plays'] for day in recent_days)

    return {
        'generated_at': current.astimezone(timezone.utc).isoformat(),
        'overall': overall,
        'by_source_type': by_source_type,
        'by_level': by_level,
        'recent_days': recent_days,
        'recent_14_days_total': recent_total,
        'today': _window_summary(today_window, charts),
        'sessions': [_window_summary(window, charts) for window in reversed(sessions)],
        'session_gap_minutes': SESSION_GAP_MINUTES,
        'targets': {
            'near_ac': _targets(charts, 'CLEAR', 'least_misses'),
            'near_acp': _targets(charts, 'AC', 'least_cools'),
        },
    }

"""Read-only personal statistics aggregated from saved scores and catalog charts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .play_counts import JOINS, SONG_ID

LAMP_KEYS = ('ACP', 'AC', 'CLEAR', 'FAILED', 'UNPLAYED')
CLEARED_LAMPS = frozenset({'ACP', 'AC', 'CLEAR'})
PRIMARY_SOURCES = ('official', 'custom')
RECENT_DAYS_WINDOW = 14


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


def _utc_date(timestamp: str | None):
    if not isinstance(timestamp, str) or not timestamp.strip():
        return None
    try:
        parsed = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).date()


def personal_stats(service, *, now: datetime | None = None) -> dict:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    today = current.astimezone(timezone.utc).date()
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

        total_plays = 0
        all_played_songs: set[int] = set()
        for row in db.execute(
            'SELECT ' + SONG_ID + ' AS song_id, r.played_at, r.completion_status, r.lamp_status, '
            'p.source_type AS session_source_type' + JOINS
        ):
            total_plays += 1
            sid = row['song_id']
            source_type = song_sources.get(sid) or row['session_source_type'] or 'unknown'
            if sid is not None and sid in song_sources:
                all_played_songs.add(sid)
                source_played_songs.setdefault(source_type, set()).add(sid)
            if source_type in source_plays:
                source_plays[source_type] += 1

            played_day = _utc_date(row['played_at'])
            if played_day is not None and start_day <= played_day <= today:
                entry = recent_by_day[played_day.isoformat()]
                entry['plays'] += 1
                if row['lamp_status'] in CLEARED_LAMPS or row['completion_status'] == 'COMPLETED':
                    entry['cleared'] += 1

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
    }

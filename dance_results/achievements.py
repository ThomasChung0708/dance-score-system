"""Presentation of verified history and transaction-local achievement comparisons.

No score rules, OCR assumptions or writes. The caller saves feedback in the
existing immutable evidence JSON only after the normal submission gates pass.
"""
from datetime import datetime, timezone
import json

from .bests_policy import ELIGIBLE, EX_POLICY, LAMP_ELIGIBLE, SCORE_ELIGIBLE, TIME_ORDER, VERIFIED_EX
from .score_comparison import POLICY as COMPARISON_POLICY, comparison, total as judgment_total
from .scoring import percentage_display

RANK = {'UNPLAYED': 0, 'FAILED': 1, 'CLEAR': 2, 'AC': 3, 'ACP': 4}
_LAMP_BY_RANK = {rank: status for status, rank in RANK.items()}
CHUNK_SIZE = 400
_DIFFICULTIES = ('EASY', 'NORMAL', 'HARD')
_EX_COMPATIBILITY_BASIS = (
    'confirmed identity, own row, nonnegative judgments, recognized scoring_version '
    'and EX=P*2+C; MAX definitions remain separate'
)
_COMPARISON_LEGACY_POLICY = (
    'recognized_EX_formulas_bridge_only_with_confirmed_identity_and_result_evidence; '
    'MAX_definitions_remain_separate'
)
_RECORD_SUMMARY_KEYS = (
    'scoring_version',
    'played_at_source',
    'basis_verified',
    'record_id',
    'ex_score',
    'max_score',
    'lamp_status',
    'completion_status',
    'played_at',
    'confirmed_at',
    'game_level',
    'total_notes',
    'feedback_json',
)

RECORD_FIELDS = (
    "json_extract(r.evidence_json,'$.scoring_version') AS scoring_version,"
    "json_extract(r.evidence_json,'$.played_at_source') AS played_at_source,"
    "json_extract(r.evidence_json,'$.max_basis_verification.verified') AS basis_verified,"
    'r.record_id,r.ex_score,r.max_score,r.lamp_status,r.completion_status,'
    'r.played_at,r.confirmed_at,r.game_level,r.total_notes,'
    "json_extract(r.evidence_json,'$.achievement_feedback') AS feedback_json"
)

_BATCH_RECORD_FIELDS = (
    RECORD_FIELDS
    + ',r.song_id,r.difficulty_id,r.session_id,r.perfect,r.cool,r.bad,r.miss,'
    + 'julianday(r.played_at) AS played_jd,'
    + 'd.song_id AS chart_song_id,d.difficulty AS chart_difficulty,'
    + "json_extract(r.evidence_json,'$.values.difficulty') AS evidence_difficulty,"
    + "CASE WHEN json_type(r.evidence_json,'$.max_basis_verification')='object' "
    + "THEN json_extract(r.evidence_json,'$.max_basis_verification') END AS max_basis_json,"
    + '(' + ELIGIBLE + ') AS is_eligible,'
    + '(' + VERIFIED_EX + ') AS is_verified_ex,'
    + '(' + SCORE_ELIGIBLE + ') AS is_score_eligible,'
    + '(' + LAMP_ELIGIBLE + ') AS is_lamp_eligible'
)


def _chunks(values, size=CHUNK_SIZE):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def empty_progress(label):
    return dict(
        difficulty=label,
        difficulty_id=None,
        best_lamp='UNPLAYED',
        best_ex_score=None,
        best_score_record=None,
        best_lamp_record=None,
        best_lamp_record_id=None,
        latest_record=None,
        record_count=0,
        completed_count=0,
        recently_updated=False,
        last_feedback=None,
        game_level=None,
        total_notes=None,
        notes_verified=False,
    )


def record_summary(row):
    if row is None:
        return None
    r = dict(row)
    maximum = r.get('max_score')
    ex = r.get('ex_score')
    difference = maximum - ex if maximum is not None and maximum > 0 and ex is not None else None
    r['max_policy'] = r.pop('scoring_version', None)
    r['max_label'] = '本系統自訂 MAX' if r['max_policy'] == 'custom-judged-v1' else '歷史／另行驗證 MAX'
    r['display'] = (
        f'MAX -{difference}'
        if difference is not None and 0 <= difference <= 150
        else percentage_display(ex, maximum)
    ) if r.get('basis_verified') else None
    raw = r.pop('feedback_json', None)
    r['max_status'] = (
        'unconfirmed'
        if maximum is None
        else ('confirmed' if r.get('basis_verified') else 'legacy_basis_unreviewed')
    )
    r.pop('basis_verified', None)
    r['feedback'] = json.loads(raw) if isinstance(raw, str) else None
    return r


def _summary_from_batch_row(row):
    if row is None:
        return None
    return record_summary({key: row[key] for key in _RECORD_SUMMARY_KEYS})


def _latest_key(row):
    jd = row['played_jd']
    return (0, -jd, -row['record_id']) if jd is not None else (1, 0.0, -row['record_id'])


def _time_order_key(row):
    jd = row['played_jd']
    return (0, jd, row['record_id']) if jd is not None else (1, 0.0, row['record_id'])


def _best_score_key(row):
    ex = row['ex_score']
    score_part = (0, -ex) if ex is not None else (1, 0)
    return (score_part, _time_order_key(row))


def _best_lamp_key(row):
    return (-RANK.get(row['lamp_status'], 0), _time_order_key(row))


def _build_comparison(rows):
    observations = {}
    full_bases = {}
    for row in rows:
        sid = row['session_id']
        raw_basis = row['max_basis_json']
        basis = json.loads(raw_basis) if isinstance(raw_basis, str) else {}
        if not isinstance(basis, dict):
            basis = {}
        if basis.get('verified') is True and type(basis.get('notes')) is int:
            full_bases.setdefault(basis.get('policy') or 'independent-max-v2', set()).add(basis['notes'])
        judged = judgment_total(row) if row['completion_status'] == 'COMPLETED' else None
        if judged is not None:
            observations[sid] = dict(
                session_id=sid,
                record_id=row['record_id'],
                judged_total=judged,
                source='immutable_formal_record',
            )
    observed = sorted({item['judged_total'] for item in observations.values()})
    conflict = len(observed) > 1 or any(len(counts) > 1 for counts in full_bases.values())
    return dict(
        policy=COMPARISON_POLICY,
        status='conflict' if conflict else 'consistent' if observed else 'first_observation',
        eligible=not conflict,
        ranking_paused=conflict,
        observed_totals=observed,
        current_judged_total=None,
        observations=sorted(observations.values(), key=lambda item: item['session_id']),
        resolution='pending_manual_investigation' if conflict else None,
        verified_full_bases={key: sorted(values) for key, values in full_bases.items()},
        legacy_policy=_COMPARISON_LEGACY_POLICY,
    )


def empty_comparison():
    return _build_comparison(())


def comparisons_for_songs(db, song_ids):
    ids = sorted({sid for sid in song_ids if sid is not None})
    if not ids:
        return {}
    chart_dids = []
    for batch in _chunks(ids):
        marks = ','.join('?' for _ in batch)
        chart_dids.extend(
            row[0]
            for row in db.execute(
                'SELECT difficulty_id FROM game_difficulties WHERE song_id IN (' + marks + ')',
                batch,
            )
        )
    query_prefix = (
        'SELECT r.record_id,r.session_id,r.song_id,r.difficulty_id,r.completion_status,'
        'r.perfect,r.cool,r.bad,r.miss,'
        'd.song_id AS chart_song_id,d.difficulty AS chart_difficulty,'
        "json_extract(r.evidence_json,'$.values.difficulty') AS evidence_difficulty,"
        "CASE WHEN json_type(r.evidence_json,'$.max_basis_verification')='object' "
        "THEN json_extract(r.evidence_json,'$.max_basis_verification') END AS max_basis_json "
        'FROM play_records r LEFT JOIN game_difficulties d ON d.difficulty_id=r.difficulty_id '
        "WHERE r.match_status='confirmed' AND "
    )
    seen = set()
    by_key = {}

    def collect(sql, params):
        for row in db.execute(sql, params):
            record_id = row['record_id']
            if record_id in seen:
                continue
            seen.add(record_id)
            item = dict(row)
            sid = item['song_id'] if item['song_id'] is not None else item['chart_song_id']
            diff = item['chart_difficulty'] if item['chart_difficulty'] is not None else item['evidence_difficulty']
            by_key.setdefault((sid, diff), []).append(item)

    for batch in _chunks(chart_dids):
        marks = ','.join('?' for _ in batch)
        collect(query_prefix + 'r.difficulty_id IN (' + marks + ')', batch)
    for batch in _chunks(ids):
        marks = ','.join('?' for _ in batch)
        collect(query_prefix + 'r.song_id IN (' + marks + ')', batch)
    return {key: _build_comparison(rows) for key, rows in by_key.items()}


def _is_recent(confirmed_at, now):
    try:
        age = (now - datetime.fromisoformat(confirmed_at)).total_seconds()
        return 0 <= age < 600
    except (TypeError, ValueError):
        return False


def _legacy_bests(eligible_rows):
    legacy_rows = [row for row in eligible_rows if (row['scoring_version'] or '') != 'custom-judged-v1']
    return dict(
        best_ex=max(
            (
                row['ex_score']
                for row in legacy_rows
                if row['completion_status'] == 'COMPLETED' and row['ex_score'] is not None
            ),
            default=None,
        ),
        lamp_rank=max((RANK.get(row['lamp_status'], 0) for row in legacy_rows), default=None),
    )


def song_result_progress(db, song_id, label):
    """Known difficulty from reviewed evidence, without a catalog metadata row.

    Unknown difficulties have no chart ranking. These aggregates never create
    or infer chart levels, full note counts or difficulty IDs.
    """
    identity = "r.song_id=? AND json_extract(r.evidence_json,'$.values.difficulty')=?"
    where = identity + ' AND ' + ELIGIBLE
    args = (song_id, label)
    p = empty_progress(label)
    count = db.execute(
        "SELECT COUNT(*),SUM(r.completion_status='COMPLETED') FROM play_records r WHERE " + where,
        args,
    ).fetchone()
    p.update(record_count=count[0], completed_count=count[1] or 0)
    if not count[0]:
        return p

    def get(order, extra=''):
        return record_summary(
            db.execute(
                'SELECT ' + RECORD_FIELDS + ' FROM play_records r WHERE ' + where + extra + ' ORDER BY ' + order + ' LIMIT 1',
                args,
            ).fetchone()
        )

    compared = comparison(db, song_id, label)
    p.update(comparison=compared, comparison_paused=compared['ranking_paused'], comparison_scope=EX_POLICY)
    p['latest_record'] = get('julianday(r.played_at) DESC,r.record_id DESC')
    p['best_score_record'] = get('r.ex_score DESC,' + TIME_ORDER, ' AND ' + VERIFIED_EX)
    p['best_ex_score'] = p['best_score_record']['ex_score'] if p['best_score_record'] else None
    p['best_lamp_record'] = get(
        "CASE r.lamp_status WHEN 'ACP' THEN 4 WHEN 'AC' THEN 3 WHEN 'CLEAR' THEN 2 WHEN 'FAILED' THEN 1 ELSE 0 END DESC,"
        + TIME_ORDER,
        ' AND r.lamp_status IS NOT NULL AND ' + VERIFIED_EX,
    )
    if p['best_lamp_record']:
        p['best_lamp'] = p['best_lamp_record']['lamp_status']
        p['best_lamp_record_id'] = p['best_lamp_record']['record_id']
    p['legacy_bests'] = dict(
        db.execute(
            "SELECT MAX(CASE WHEN r.completion_status='COMPLETED' THEN r.ex_score END) AS best_ex,"
            " MAX(CASE r.lamp_status WHEN 'ACP' THEN 4 WHEN 'AC' THEN 3 WHEN 'CLEAR' THEN 2 WHEN 'FAILED' THEN 1 ELSE 0 END) AS lamp_rank"
            ' FROM play_records r WHERE '
            + where
            + " AND COALESCE(json_extract(r.evidence_json,'$.scoring_version'),'')!='custom-judged-v1'",
            args,
        ).fetchone()
    )
    if not compared['ranking_paused'] and p['best_score_record']:
        p['comparison_basis_notes'] = p['best_score_record']['total_notes']
    if compared['ranking_paused'] and p['best_score_record']:
        p['best_score_record']['display'] = None
    p['recently_updated'] = _is_recent(p['latest_record']['confirmed_at'], datetime.now(timezone.utc))
    p['last_feedback'] = p['latest_record']['feedback']
    from .performance import update_summary
    p['last_update'] = update_summary(p['latest_record'], p['last_feedback'], eligible=True)
    return p


def best_lamps_for_songs(db, song_ids):
    """The same chart lamps as progress_for_songs, without loading record details.

    Catalog charts use difficulty_bests (including its legacy fallback); charts
    known only from result evidence use VERIFIED_EX, like song_result_progress.
    Only charts with an earned best lamp are included, never empty placeholders.
    """
    ids = sorted(set(song_ids))
    result = {sid: {} for sid in ids}
    rank_sql = 'CASE r.lamp_status ' + ' '.join(
        f"WHEN '{status}' THEN {rank}" for status, rank in RANK.items()
    ) + ' ELSE 0 END'
    for batch in _chunks(ids):
        marks = ','.join('?' for _ in batch)
        for row in db.execute(
            'SELECT song_id,difficulty,best_clear_lamp FROM difficulty_bests '
            'WHERE song_id IN (' + marks + ')',
            batch,
        ):
            if row['best_clear_lamp'] in ('FAILED', 'CLEAR', 'AC', 'ACP'):
                result[row['song_id']][row['difficulty']] = row['best_clear_lamp']
        for row in db.execute(
            "SELECT r.song_id,json_extract(r.evidence_json,'$.values.difficulty') AS label,"
            'MAX(' + rank_sql + ') AS lamp_rank FROM play_records r '
            'WHERE r.song_id IN (' + marks + ') AND ' + VERIFIED_EX
            + ' AND NOT EXISTS(SELECT 1 FROM game_difficulties d WHERE d.song_id=r.song_id '
            "AND d.difficulty=json_extract(r.evidence_json,'$.values.difficulty')) "
            'GROUP BY r.song_id,label',
            batch,
        ):
            if row['label'] in _DIFFICULTIES and row['lamp_rank'] > 0:
                result[row['song_id']][row['label']] = _LAMP_BY_RANK[row['lamp_rank']]
    return result


def progress_for_songs(db, song_ids):
    """Bounded to the requested song page using chunked batch queries."""
    ids = sorted(set(song_ids))
    result = {sid: [empty_progress(label) for label in _DIFFICULTIES] for sid in ids}
    if not ids:
        return result

    charts = {}
    chart_dids = []
    for batch in _chunks(ids):
        marks = ','.join('?' for _ in batch)
        for row in db.execute(
            'SELECT difficulty_id,song_id,difficulty,game_level,total_notes,notes_verified '
            'FROM game_difficulties WHERE song_id IN (' + marks + ')',
            batch,
        ):
            chart = dict(row)
            charts[(chart['song_id'], chart['difficulty'])] = chart
            chart_dids.append(chart['difficulty_id'])

    seen = set()
    by_did = {}
    by_song_diff = {}
    comp_by_key = {}
    query_prefix = (
        'SELECT '
        + _BATCH_RECORD_FIELDS
        + ' FROM play_records r LEFT JOIN game_difficulties d ON d.difficulty_id=r.difficulty_id '
        + "WHERE r.match_status='confirmed' AND "
    )

    def collect(sql, params):
        for row in db.execute(sql, params):
            record_id = row['record_id']
            if record_id in seen:
                continue
            seen.add(record_id)
            item = dict(row)
            if item['difficulty_id'] is not None:
                by_did.setdefault(item['difficulty_id'], []).append(item)
            if item['song_id'] is not None and item['evidence_difficulty'] is not None:
                by_song_diff.setdefault((item['song_id'], item['evidence_difficulty']), []).append(item)
            comp_sid = item['song_id'] if item['song_id'] is not None else item['chart_song_id']
            comp_diff = (
                item['chart_difficulty']
                if item['chart_difficulty'] is not None
                else item['evidence_difficulty']
            )
            comp_by_key.setdefault((comp_sid, comp_diff), []).append(item)

    for batch in _chunks(chart_dids):
        marks = ','.join('?' for _ in batch)
        collect(query_prefix + 'r.difficulty_id IN (' + marks + ')', batch)
    for batch in _chunks(ids):
        marks = ','.join('?' for _ in batch)
        collect(query_prefix + 'r.song_id IN (' + marks + ')', batch)

    from .performance import update_summary
    now = datetime.now(timezone.utc)

    for sid in ids:
        for index, label in enumerate(_DIFFICULTIES):
            p = result[sid][index]
            chart = charts.get((sid, label))
            if chart is not None:
                did = chart['difficulty_id']
                did_rows = by_did.get(did, ())
                ev_rows = by_song_diff.get((sid, label), ())
                if not ev_rows:
                    slot_rows = did_rows
                elif not did_rows:
                    slot_rows = ev_rows
                else:
                    merged = {row['record_id']: row for row in did_rows}
                    for row in ev_rows:
                        merged[row['record_id']] = row
                    slot_rows = tuple(merged.values())

                eligible_rows = [row for row in slot_rows if row['is_eligible']]
                score_rows = [row for row in slot_rows if row['is_score_eligible']]
                lamp_rows = [row for row in slot_rows if row['is_lamp_eligible']]
                best_ex_score = max(
                    (row['ex_score'] for row in score_rows if row['ex_score'] is not None),
                    default=None,
                )
                if lamp_rows:
                    best_rank = max(RANK.get(row['lamp_status'], 0) for row in lamp_rows)
                    best_lamp = _LAMP_BY_RANK.get(best_rank, 'UNPLAYED')
                else:
                    best_lamp = 'UNPLAYED'
                p.update(
                    difficulty_id=did,
                    best_lamp=best_lamp,
                    best_ex_score=best_ex_score,
                    game_level=chart['game_level'],
                    total_notes=chart['total_notes'],
                    notes_verified=bool(chart['notes_verified']),
                    record_count=len(eligible_rows),
                    completed_count=sum(1 for row in eligible_rows if row['completion_status'] == 'COMPLETED'),
                )
                if not eligible_rows:
                    continue
                latest_row = min(eligible_rows, key=_latest_key)
                best_score_row = min(score_rows, key=_best_score_key) if score_rows else None
                matching_lamp_rows = [row for row in lamp_rows if row['lamp_status'] == best_lamp]
                best_lamp_row = min(matching_lamp_rows, key=_time_order_key) if matching_lamp_rows else None
                p['latest_record'] = _summary_from_batch_row(latest_row)
                p['best_score_record'] = _summary_from_batch_row(best_score_row)
                p['best_lamp_record'] = _summary_from_batch_row(best_lamp_row)
                p['best_lamp_record_id'] = (
                    p['best_lamp_record']['record_id'] if p['best_lamp_record'] else None
                )
                compared = _build_comparison(comp_by_key.get((sid, label), ()))
                p['comparison'] = compared
                p['comparison_paused'] = compared['ranking_paused']
                p['comparison_scope'] = (
                    EX_POLICY if any(row['is_verified_ex'] for row in slot_rows) else 'legacy_unclassified'
                )
                p['ex_compatibility_basis'] = _EX_COMPATIBILITY_BASIS
                p['legacy_bests'] = _legacy_bests(eligible_rows)
                if p['comparison_scope'] == EX_POLICY and not compared['ranking_paused']:
                    p['comparison_basis_notes'] = (
                        p['best_score_record']['total_notes'] if p['best_score_record'] else None
                    )
                if compared['ranking_paused'] and p['best_score_record']:
                    p['best_score_record']['display'] = None
                p['last_feedback'] = p['latest_record']['feedback']
                p['last_update'] = update_summary(
                    p['latest_record'], p['last_feedback'], eligible=bool(latest_row['is_verified_ex'])
                )
                p['recently_updated'] = _is_recent(p['latest_record']['confirmed_at'], now)
            else:
                slot_rows = by_song_diff.get((sid, label), ())
                eligible_rows = [row for row in slot_rows if row['is_eligible']]
                p.update(
                    record_count=len(eligible_rows),
                    completed_count=sum(1 for row in eligible_rows if row['completion_status'] == 'COMPLETED'),
                )
                if not eligible_rows:
                    continue
                compared = _build_comparison(comp_by_key.get((sid, label), ()))
                p.update(
                    comparison=compared,
                    comparison_paused=compared['ranking_paused'],
                    comparison_scope=EX_POLICY,
                )
                latest_row = min(eligible_rows, key=_latest_key)
                verified_eligible = [row for row in eligible_rows if row['is_verified_ex']]
                best_score_row = min(verified_eligible, key=_best_score_key) if verified_eligible else None
                verified_lamps = [row for row in verified_eligible if row['lamp_status'] is not None]
                best_lamp_row = min(verified_lamps, key=_best_lamp_key) if verified_lamps else None
                p['latest_record'] = _summary_from_batch_row(latest_row)
                p['best_score_record'] = _summary_from_batch_row(best_score_row)
                p['best_ex_score'] = p['best_score_record']['ex_score'] if p['best_score_record'] else None
                p['best_lamp_record'] = _summary_from_batch_row(best_lamp_row)
                if p['best_lamp_record']:
                    p['best_lamp'] = p['best_lamp_record']['lamp_status']
                    p['best_lamp_record_id'] = p['best_lamp_record']['record_id']
                p['legacy_bests'] = _legacy_bests(eligible_rows)
                if not compared['ranking_paused'] and p['best_score_record']:
                    p['comparison_basis_notes'] = p['best_score_record']['total_notes']
                if compared['ranking_paused'] and p['best_score_record']:
                    p['best_score_record']['display'] = None
                p['recently_updated'] = _is_recent(p['latest_record']['confirmed_at'], now)
                p['last_feedback'] = p['latest_record']['feedback']
                p['last_update'] = update_summary(p['latest_record'], p['last_feedback'], eligible=True)

    return result


def feedback(before, *, ex_score, lamp, completion, comparison_paused=False, new_policy=False):
    """Two independent strict comparisons; a verified FAILED can improve EX."""
    old_score = before['best_ex_score']
    old_lamp = before['best_lamp']
    if comparison_paused:
        return dict(
            version=2,
            first_record=False,
            first_clear=False,
            first_ac=False,
            first_acp=False,
            new_score=False,
            new_lamp=False,
            events=['SAVED'],
            primary='SAVED',
            old_best_score=old_score,
            best_ex_score=old_score,
            score_delta=None,
            old_best_lamp=old_lamp,
            best_lamp=old_lamp,
            current_lamp=lamp,
            tone='SAVED',
            comparison_paused=True,
        )
    if before.get('comparison_scope') == 'legacy_unclassified' and old_score is not None:
        return dict(
            version=2,
            first_record=False,
            first_clear=False,
            first_ac=False,
            first_acp=False,
            new_score=False,
            new_lamp=False,
            events=['SAVED'],
            primary='SAVED',
            old_best_score=None,
            best_ex_score=ex_score,
            score_delta=None,
            old_best_lamp='UNPLAYED',
            best_lamp=lamp or 'UNPLAYED',
            current_lamp=lamp,
            tone='SAVED',
            new_comparison_group=True,
        )
    completed = completion == 'COMPLETED'
    new_score = completion in ('COMPLETED', 'FAILED') and (old_score is None or ex_score > old_score)
    best_lamp = lamp if RANK.get(lamp, 0) > RANK[old_lamp] else old_lamp
    new_lamp = RANK[best_lamp] > RANK[old_lamp]
    first_record = before['record_count'] == 0
    first_clear = completed and before['completed_count'] == 0
    first_ac = completed and lamp == 'AC' and RANK[old_lamp] < RANK['AC']
    first_acp = completed and lamp == 'ACP' and RANK[old_lamp] < RANK['ACP']
    flags = dict(
        first_record=first_record,
        first_clear=first_clear,
        first_ac=first_ac,
        first_acp=first_acp,
        new_score=bool(new_score),
        new_lamp=new_lamp,
    )
    events = [
        key.upper()
        for key in ('first_record', 'first_clear', 'first_ac', 'first_acp', 'new_score', 'new_lamp')
        if flags[key]
    ]
    if not events:
        events = ['SAVED']
    if first_acp:
        primary = 'FIRST ACP'
    elif new_lamp and best_lamp == 'ACP':
        primary = 'NEW LAMP'
    elif first_ac:
        primary = 'FIRST AC'
    elif new_lamp and best_lamp == 'AC':
        primary = 'NEW LAMP'
    elif first_clear:
        primary = 'FIRST CLEAR'
    elif new_lamp and best_lamp != 'FAILED':
        primary = 'NEW LAMP'
    elif new_score:
        primary = 'NEW SCORE'
    elif first_record:
        primary = 'FIRST RECORD'
    else:
        primary = 'SAVED'
    return dict(
        version=3,
        **flags,
        events=events,
        primary=primary,
        old_best_score=old_score,
        ex_comparison_policy=EX_POLICY,
        score_update=dict(
            type='SCORE_UPDATE',
            previous=old_score,
            current=ex_score,
            improvement=ex_score - old_score if old_score is not None else None,
            first_best=old_score is None,
        ) if new_score else None,
        lamp_update=dict(type='LAMP_UPDATE', previous=old_lamp, current=best_lamp) if new_lamp else None,
        best_ex_score=ex_score if new_score else old_score,
        score_delta=ex_score - old_score if new_score and old_score is not None else None,
        old_best_lamp=old_lamp,
        best_lamp=best_lamp,
        current_lamp=lamp,
        tone=(
            'SCORE'
            if new_score and not completed
            else 'FAILED'
            if not completed
            else (best_lamp if new_lamp else 'SCORE' if new_score else 'SAVED')
        ),
    )

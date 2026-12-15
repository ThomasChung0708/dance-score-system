"""EX compatibility is explicit and independent of a record's MAX definition."""
from __future__ import annotations

EX_POLICY = 'confirmed-perfect2-cool1-v1'
KNOWN_VERSIONS = ('iidx-v1', 'iidx-v2-independent-max', 'custom-judged-v1')
_KNOWN_VERSIONS_SQL = ','.join(f"'{version}'" for version in KNOWN_VERSIONS)


def _validate_alias(alias: str) -> str:
    if not isinstance(alias, str) or not alias.isidentifier():
        raise ValueError(f'Invalid SQL table alias: {alias!r}')
    return alias


def eligible_sql(alias: str = 'r') -> str:
    a = _validate_alias(alias)
    return (
        f"({a}.match_status='confirmed' AND ({a}.validation_status='verified' OR "
        f"({a}.validation_status='pending' AND {a}.confirmation_method='manual_note_exception' "
        f"AND {a}.lamp_status IS NULL "
        f"AND json_extract({a}.evidence_json,'$.note_exception.authorized')=1)) "
        f"OR ({a}.match_status='confirmed' AND {a}.validation_status='pending' "
        f"AND {a}.lamp_status IS NULL "
        f"AND json_extract({a}.evidence_json,'$.result_verification.confirmed') IS 1))"
    )


def arithmetic_sql(alias: str = 'r') -> str:
    a = _validate_alias(alias)
    return (
        f"typeof({a}.perfect)='integer' AND {a}.perfect>=0 AND "
        f"typeof({a}.cool)='integer' AND {a}.cool>=0 AND "
        f"typeof({a}.bad)='integer' AND {a}.bad>=0 AND "
        f"typeof({a}.miss)='integer' AND {a}.miss>=0 AND "
        f"{a}.ex_score=2*{a}.perfect+{a}.cool"
    )


def proof_sql(alias: str = 'r') -> str:
    a = _validate_alias(alias)
    return (
        f"{a}.review_id IS NOT NULL AND length({a}.screenshot_sha256)=64 AND "
        f"json_extract({a}.evidence_json,'$.screenshot_sha256')={a}.screenshot_sha256 AND "
        f"json_extract({a}.evidence_json,'$.values.perfect')={a}.perfect AND "
        f"json_extract({a}.evidence_json,'$.values.cool')={a}.cool AND "
        f"json_extract({a}.evidence_json,'$.values.bad')={a}.bad AND "
        f"json_extract({a}.evidence_json,'$.values.miss')={a}.miss AND "
        f"(EXISTS(SELECT 1 FROM game_difficulties identity_chart "
        f"WHERE identity_chart.difficulty_id={a}.difficulty_id "
        f"AND json_extract({a}.evidence_json,'$.song.song_id')=identity_chart.song_id "
        f"AND json_extract({a}.evidence_json,'$.values.difficulty')=identity_chart.difficulty) "
        f"OR ({a}.difficulty_id IS NULL AND "
        f"EXISTS(SELECT 1 FROM songs identity_song "
        f"WHERE identity_song.song_id=json_extract({a}.evidence_json,'$.song.song_id') "
        f"AND identity_song.source_type='custom') AND "
        f"json_extract({a}.evidence_json,'$.values.difficulty') IN ('EASY','NORMAL','HARD'))) AND "
        f"(json_extract({a}.evidence_json,'$.result_verification.confirmed') IS 1 OR "
        f"(json_extract({a}.evidence_json,'$.review.identity_confirmation.source')='explicit_user_review' AND "
        f"json_extract({a}.evidence_json,'$.review.draft.identity_reviewed') IS 1 AND "
        f"json_extract({a}.evidence_json,'$.review.draft.player_verified') IS 1))"
    )


def verified_ex_sql(alias: str = 'r') -> str:
    a = _validate_alias(alias)
    return (
        f"({eligible_sql(a)}) AND ({arithmetic_sql(a)}) "
        f"AND json_extract({a}.evidence_json,'$.scoring_version') IN ({_KNOWN_VERSIONS_SQL}) "
        f"AND ({proof_sql(a)}) "
        f"AND json_extract({a}.evidence_json,'$.comparison.eligible') IS NOT 0"
    )


def legacy_raw_sql(alias: str = 'r') -> str:
    a = _validate_alias(alias)
    return (
        f"({eligible_sql(a)}) AND {a}.review_id IS NULL "
        f"AND json_extract({a}.evidence_json,'$.scoring_version') IS NULL"
    )


def no_verified_sql(alias: str = 'r', check_alias: str = 'cr') -> str:
    a = _validate_alias(alias)
    c = _validate_alias(check_alias)
    return (
        f"NOT EXISTS(SELECT 1 FROM play_records {c} "
        f"WHERE {c}.difficulty_id={a}.difficulty_id AND {verified_ex_sql(c)})"
    )


def score_eligible_sql(alias: str = 'r', check_alias: str = 'cr') -> str:
    a = _validate_alias(alias)
    return (
        f"(({verified_ex_sql(a)}) OR "
        f"({legacy_raw_sql(a)} AND {a}.completion_status='COMPLETED' "
        f"AND {no_verified_sql(a, check_alias)}))"
    )


def lamp_eligible_sql(alias: str = 'r', check_alias: str = 'cr') -> str:
    a = _validate_alias(alias)
    return (
        f"(({verified_ex_sql(a)}) OR "
        f"({legacy_raw_sql(a)} AND {no_verified_sql(a, check_alias)})) "
        f"AND {a}.lamp_status IN ('FAILED','CLEAR','AC','ACP')"
    )


ELIGIBLE = eligible_sql('r')
ARITHMETIC = arithmetic_sql('r')
PROOF = proof_sql('r')
VERIFIED_EX = verified_ex_sql('r')
LEGACY_RAW = legacy_raw_sql('r')
NO_VERIFIED = no_verified_sql('r', 'cr')
SCORE_ELIGIBLE = score_eligible_sql('r')
LAMP_ELIGIBLE = lamp_eligible_sql('r')
TIME_ORDER = (
    "CASE WHEN julianday(r.played_at) IS NULL THEN 1 ELSE 0 END,"
    "julianday(r.played_at),r.record_id"
)
BESTS_VIEW = (
    "CREATE VIEW difficulty_bests AS SELECT d.difficulty_id,d.song_id,d.difficulty,"
    f"(SELECT MAX(r.ex_score) FROM play_records r WHERE r.difficulty_id=d.difficulty_id AND {SCORE_ELIGIBLE}) AS highest_ex_score,"
    "CASE (SELECT MAX("
    "CASE r.lamp_status WHEN 'ACP' THEN 4 WHEN 'AC' THEN 3 WHEN 'CLEAR' THEN 2 WHEN 'FAILED' THEN 1 ELSE 0 END"
    f") FROM play_records r WHERE r.difficulty_id=d.difficulty_id AND {LAMP_ELIGIBLE}) "
    "WHEN 4 THEN 'ACP' WHEN 3 THEN 'AC' WHEN 2 THEN 'CLEAR' WHEN 1 THEN 'FAILED' ELSE 'UNPLAYED' END AS best_clear_lamp "
    "FROM game_difficulties d"
)

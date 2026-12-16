"""Schema 12: index play_records(song_id) and rebuild view/triggers from explicit SQL."""
from __future__ import annotations

from datetime import datetime, timezone
import json

from .bests_policy import lamp_eligible_sql, score_eligible_sql
from .sqlite_safety import audit, check_integrity, projection, verified_backup

_IS_CUSTOM_JUDGED = (
    "COALESCE(json_extract(NEW.evidence_json,'$.scoring_version'),'')='custom-judged-v1'"
)
_NON_CUSTOM_NOTE_DIFF = (
    "(COALESCE(json_extract(NEW.evidence_json,'$.note_sources.note_count_difference'),0)!=0 "
    f"AND NOT ({_IS_CUSTOM_JUDGED}))"
)


def validation_sql() -> str:
    formal_branch = f"""(NEW.review_id IS NOT NULL AND (
    NEW.confirmation_method IS NULL
    OR NEW.confirmation_method NOT IN ('manual_review','manual_note_exception','verified_auto')
    OR (NEW.difficulty_id IS NULL AND NEW.song_id IS NULL)
    OR NEW.match_status!='confirmed'
    OR NEW.validation_status NOT IN ('verified','pending')
    OR NEW.game_level IS NULL OR NEW.game_level<=0
    OR NEW.max_combo IS NULL OR NEW.game_score IS NULL
    OR NEW.max_combo>NEW.perfect+NEW.cool
    OR typeof(NEW.perfect)!='integer' OR typeof(NEW.cool)!='integer'
    OR typeof(NEW.bad)!='integer' OR typeof(NEW.miss)!='integer'
    OR typeof(NEW.ex_score)!='integer' OR NEW.ex_score!=2*NEW.perfect+NEW.cool
    OR NEW.screenshot_path IS NULL OR NEW.screenshot_sha256 IS NULL OR length(NEW.screenshot_sha256)!=64
    OR NEW.submission_hash IS NULL OR length(NEW.submission_hash)!=64 OR NEW.confirmed_at IS NULL
    OR NEW.review_revision IS NULL OR NEW.review_revision<0
    OR (NEW.review_revision=0 AND NEW.confirmation_method!='verified_auto')
    OR json_extract(NEW.evidence_json,'$.result_verification.confirmed') IS NOT 1
    OR (NEW.max_score IS NULL AND (
        NEW.total_notes IS NOT NULL OR NEW.percentage IS NOT NULL OR NEW.max_difference IS NOT NULL
    ))
    OR (NEW.max_score IS NOT NULL AND (
        NEW.total_notes IS NULL OR NEW.max_difference IS NULL OR NEW.percentage IS NULL
        OR NEW.max_score!=2*NEW.total_notes
        OR NEW.max_difference!=NEW.max_score-NEW.ex_score
        OR json_extract(NEW.evidence_json,'$.max_basis_verification.verified') IS NOT 1
        OR json_extract(NEW.evidence_json,'$.note_sources.max_basis_notes') IS NOT NEW.total_notes
    ))
    OR (NEW.lamp_status IS NULL AND (
        NEW.validation_status!='pending'
        OR NEW.completion_status!='COMPLETED'
        OR ((NEW.bad!=0 OR NEW.miss!=0)
            AND json_extract(NEW.evidence_json,'$.comparison.eligible') IS NOT 0)
    ))
    OR (NEW.lamp_status IN ('AC','ACP') AND (
        NEW.max_score IS NULL
        OR NEW.perfect+NEW.cool+NEW.bad+NEW.miss!=NEW.total_notes
        OR {_NON_CUSTOM_NOTE_DIFF}
    ))
    OR (NEW.confirmation_method='verified_auto' AND (
        json_extract(NEW.evidence_json,'$.automatic.authorized') IS NOT 1
        OR {_NON_CUSTOM_NOTE_DIFF}
    ))
    OR (NEW.completion_status='COMPLETED' AND {_NON_CUSTOM_NOTE_DIFF} AND (
        NEW.confirmation_method!='manual_note_exception'
        OR json_extract(NEW.evidence_json,'$.note_exception.authorized') IS NOT 1
        OR json_extract(NEW.evidence_json,'$.note_exception.scope') IS NOT 'this_session_and_review_only'
        OR json_extract(NEW.evidence_json,'$.note_exception.difference') IS NOT json_extract(NEW.evidence_json,'$.note_sources.note_count_difference')
        OR json_extract(NEW.evidence_json,'$.note_exception.review.judgments') IS NOT 1
        OR json_extract(NEW.evidence_json,'$.note_exception.review.identity') IS NOT 1
        OR json_extract(NEW.evidence_json,'$.note_exception.review.source_confirmed') IS NOT 1
        OR json_extract(NEW.evidence_json,'$.note_exception.review.difference') IS NOT 1
    ))
    OR (NEW.difficulty_id IS NOT NULL AND NOT EXISTS(
        SELECT 1 FROM game_difficulties d
        WHERE d.difficulty_id=NEW.difficulty_id
            AND (d.game_level IS NULL OR d.game_level=NEW.game_level)
            AND (d.notes_verified=0
                OR d.total_notes IS json_extract(NEW.evidence_json,'$.note_sources.catalog_total_notes'))
    ))
))"""

    custom_branch = f"""({_IS_CUSTOM_JUDGED} AND (
    NEW.completion_status!='COMPLETED'
    OR json_extract(NEW.evidence_json,'$.max_basis_verification.policy') IS NOT 'custom-judged-v1'
    OR json_extract(NEW.evidence_json,'$.max_basis_verification.is_official_game_max') IS NOT 0
    OR json_extract(NEW.evidence_json,'$.note_sources.judged_total') IS NOT NEW.perfect+NEW.cool+NEW.bad+NEW.miss
    OR json_extract(NEW.evidence_json,'$.lamp_verification.source') IS NOT 'system_result_judgments'
    OR (NEW.perfect+NEW.cool+NEW.bad+NEW.miss>0 AND (
        NEW.total_notes IS NOT NEW.perfect+NEW.cool+NEW.bad+NEW.miss
        OR NEW.max_score IS NOT 2*NEW.total_notes
        OR json_extract(NEW.evidence_json,'$.max_basis_verification.source') IS NOT 'completed_result_judged_total'
    ))
    OR (json_extract(NEW.evidence_json,'$.comparison.eligible') IS NOT 1
        AND (NEW.lamp_status IS NOT NULL OR NEW.confirmation_method='verified_auto'))
    OR (EXISTS(
        SELECT 1 FROM play_records pr
        WHERE (pr.difficulty_id=NEW.difficulty_id
                OR (pr.song_id=NEW.song_id
                    AND json_extract(pr.evidence_json,'$.values.difficulty') IS json_extract(NEW.evidence_json,'$.values.difficulty')))
            AND pr.session_id!=NEW.session_id
            AND pr.completion_status='COMPLETED'
            AND pr.match_status='confirmed'
            AND pr.perfect+pr.cool+pr.bad+pr.miss!=NEW.perfect+NEW.cool+NEW.bad+NEW.miss
    ) AND (
        json_extract(NEW.evidence_json,'$.comparison.eligible') IS NOT 0
        OR NEW.lamp_status IS NOT NULL
        OR NEW.confirmation_method='verified_auto'
    ))
    OR (json_extract(NEW.evidence_json,'$.comparison.eligible') IS 0 AND (
        json_extract(NEW.evidence_json,'$.achievement_feedback.new_score') IS 1
        OR json_extract(NEW.evidence_json,'$.achievement_feedback.new_lamp') IS 1
    ))
))"""

    ineligible_feedback_branch = (
        "(NEW.review_id IS NOT NULL "
        "AND json_extract(NEW.evidence_json,'$.comparison.eligible') IS 0 "
        "AND (json_extract(NEW.evidence_json,'$.achievement_feedback.new_score') IS 1 "
        "OR json_extract(NEW.evidence_json,'$.achievement_feedback.new_lamp') IS 1))"
    )

    uncharted_branch = """(NEW.song_id IS NOT NULL AND (
    NOT EXISTS(
        SELECT 1 FROM songs s
        WHERE s.song_id=NEW.song_id
            AND s.source_type='custom'
            AND s.song_id IS json_extract(NEW.evidence_json,'$.song.song_id')
            AND s.root_id IS json_extract(NEW.evidence_json,'$.song.root_id')
            AND s.relative_folder IS json_extract(NEW.evidence_json,'$.song.relative_folder')
    )
    OR NEW.difficulty_id IS NOT NULL
    OR json_extract(NEW.evidence_json,'$.difficulty') IS NOT NULL
    OR EXISTS(
        SELECT 1 FROM game_difficulties d
        WHERE d.song_id=NEW.song_id
            AND (json_extract(NEW.evidence_json,'$.values.difficulty') IS NULL
                OR d.difficulty=json_extract(NEW.evidence_json,'$.values.difficulty'))
    )
))"""

    return (
        f"({formal_branch} OR {custom_branch} "
        f"OR {ineligible_feedback_branch} OR {uncharted_branch})"
    )


def bests_view_sql() -> str:
    score = score_eligible_sql('r')
    lamp = lamp_eligible_sql('r')
    identity = (
        "(r.difficulty_id=d.difficulty_id OR "
        "(r.song_id=d.song_id AND json_extract(r.evidence_json,'$.values.difficulty')=d.difficulty))"
    )
    return (
        "CREATE VIEW difficulty_bests AS "
        "SELECT d.difficulty_id,d.song_id,d.difficulty,"
        f"(SELECT MAX(r.ex_score) FROM play_records r WHERE {identity} AND {score}) AS highest_ex_score,"
        "CASE (SELECT MAX("
        "CASE r.lamp_status WHEN 'ACP' THEN 4 WHEN 'AC' THEN 3 WHEN 'CLEAR' THEN 2 WHEN 'FAILED' THEN 1 ELSE 0 END"
        f") FROM play_records r WHERE {identity} AND {lamp}) "
        "WHEN 4 THEN 'ACP' WHEN 3 THEN 'AC' WHEN 2 THEN 'CLEAR' WHEN 1 THEN 'FAILED' ELSE 'UNPLAYED' "
        "END AS best_clear_lamp "
        "FROM ("
        "SELECT difficulty_id,song_id,difficulty FROM game_difficulties "
        "UNION "
        "SELECT NULL,r.song_id,json_extract(r.evidence_json,'$.values.difficulty') "
        "FROM play_records r "
        "WHERE r.song_id IS NOT NULL "
        "AND json_extract(r.evidence_json,'$.values.difficulty') IN ('EASY','NORMAL','HARD') "
        "AND NOT EXISTS(SELECT 1 FROM game_difficulties gd "
        "WHERE gd.song_id=r.song_id "
        "AND gd.difficulty=json_extract(r.evidence_json,'$.values.difficulty'))"
        ") d"
    )


def migrate_v11(db, path, *, new_database: bool = False) -> dict:
    if db.in_transaction:
        raise ValueError('Migration requires an independent transaction.')
    try:
        db.execute('BEGIN IMMEDIATE')
        check_integrity(db)
        columns = projection(db)
        before = audit(db, columns)
        backup = None if new_database else verified_backup(db, path, 'pre-v12-song-index')

        db.execute('CREATE INDEX IF NOT EXISTS records_song_index ON play_records(song_id)')

        bests_query = 'SELECT * FROM difficulty_bests ORDER BY song_id, difficulty, difficulty_id'
        bests = [tuple(r) for r in db.execute(bests_query)]

        trigger_when = validation_sql()
        for name, operation in (
            ('formal_record_valid_insert', 'INSERT'),
            ('formal_record_valid_update', 'UPDATE'),
        ):
            db.execute('DROP TRIGGER IF EXISTS ' + name)
            db.execute(
                f'CREATE TRIGGER {name} BEFORE {operation} ON play_records '
                f'WHEN {trigger_when} '
                "BEGIN SELECT RAISE(ABORT,'formal result MAX or comparison evidence is incomplete'); END"
            )

        db.execute('DROP VIEW IF EXISTS difficulty_bests')
        db.execute(bests_view_sql())

        after = audit(db, columns)
        check_integrity(db)
        if before != after or bests != [tuple(r) for r in db.execute(bests_query)]:
            raise ValueError('Historical data or bests changed; migration rolled back.')

        result = dict(
            from_version=11,
            to_version=12,
            backup_path=backup,
            before=before,
            after=after,
            all_ids_values_and_history_preserved=True,
            old_bests_unchanged=True,
        )
        db.execute(
            'INSERT INTO schema_migrations VALUES(?,?,?,?)',
            (12, datetime.now(timezone.utc).isoformat(), backup, json.dumps(result, ensure_ascii=False)),
        )
        db.execute('PRAGMA user_version=12')
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise

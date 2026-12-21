"""Per-chart observed judgment ranges; no implicit reconciliation or writes."""
import json

POLICY='custom-judged-v1'
SOURCE='completed_result_judged_total'


def total(values):
    counts=[values.get(k) for k in ('perfect','cool','bad','miss')]
    return sum(counts) if all(type(n) is int and 0<=n<=10**7 for n in counts) else None


def comparison(
    db,
    song_id,
    difficulty,
    judged_total=None,
    *,
    max_basis_notes=None,
    max_basis_policy=None,
    confirmed_only=False,
):
    observations={}
    full_bases={}
    for r in db.execute("SELECT r.session_id,r.record_id,r.completion_status,r.perfect,r.cool,r.bad,r.miss,r.evidence_json,r.confirmation_method FROM play_records r LEFT JOIN game_difficulties d ON d.difficulty_id=r.difficulty_id WHERE (r.difficulty_id IN (SELECT difficulty_id FROM game_difficulties WHERE song_id=?) OR r.song_id=?) AND COALESCE(r.song_id,d.song_id)=? AND COALESCE(d.difficulty,json_extract(r.evidence_json,'$.values.difficulty')) IS ? AND r.match_status='confirmed'",(song_id,song_id,song_id,difficulty)):
        if confirmed_only and r['confirmation_method'] not in ('manual_review', 'manual_note_exception', 'verified_auto'):
            continue
        sid=r['session_id']
        e=json.loads(r['evidence_json']);basis=e.get('max_basis_verification') or {}
        if basis.get('verified') is True and type(basis.get('notes')) is int:
            full_bases.setdefault(basis.get('policy') or 'independent-max-v2',set()).add(basis['notes'])
        n=total(dict(r)) if r['completion_status']=='COMPLETED' else None
        if n is not None:observations[sid]=dict(session_id=sid,record_id=r['record_id'],judged_total=n,source='immutable_formal_record')
    observed=sorted({v['judged_total'] for v in observations.values()})
    all_counts=set(observed)
    if type(judged_total) is int:all_counts.add(judged_total)
    if type(max_basis_notes) is int:full_bases.setdefault(max_basis_policy or 'independent-max-v2',set()).add(max_basis_notes)
    # Distinct MAX definitions are not the same counter. Only contradictory
    # complete judgment ranges or bases within one known policy pause EX updates.
    conflict=len(all_counts)>1 or any(len(counts)>1 for counts in full_bases.values())
    return dict(policy=POLICY,status='conflict' if conflict else 'consistent' if observed else 'first_observation',
        eligible=not conflict,ranking_paused=conflict,observed_totals=observed,current_judged_total=judged_total,
        observations=sorted(observations.values(),key=lambda r:r['session_id']),
        resolution='pending_manual_investigation' if conflict else None,
        verified_full_bases={k:sorted(v) for k,v in full_bases.items()},
        legacy_policy='recognized_EX_formulas_bridge_only_with_confirmed_identity_and_result_evidence; MAX_definitions_remain_separate')


def completed_basis(values,identity_confirmed):
    n=total(values)
    valid=bool(identity_confirmed and values.get('completion_status')=='COMPLETED' and n is not None and n>0)
    return dict(verified=valid,notes=n if valid else None,source=SOURCE if valid else None,
        policy=POLICY,scope='this_session_and_review_only',is_official_game_max=False,
        verification_method='confirmed_result_judgments_custom_policy' if valid else None,
        label='本系統自訂 MAX（結算判定合計 × 2）')

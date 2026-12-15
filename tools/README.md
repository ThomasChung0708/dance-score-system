# Tools

This directory holds 8 Python utility scripts. There are 5 scripts at the `tools/` root and 3 unreferenced historical scripts in `tools/archive/`.

## Documented validation tools

These 5 scripts remain in `tools/` because documentation in `docs/` references their module paths directly.

| Script | Referenced by | Purpose |
| --- | --- | --- |
| `tools/phase5d2_validate.py` | `docs/PHASE5D2_INDEPENDENT_BESTS.md` | Audit the Phase 5D.2 production migration without creating gameplay records. |
| `tools/validate_phase5b.py` | `docs/PHASE5B_LAMPS.md` | Run the read-only final audit for the Phase 5B GUI exercise and catalog. |
| `tools/validate_phase5d.py` | `docs/PHASE5D_DOWNLOADS_RECENT.md` | Audit Phase 5D production preservation, refresh evidence, and isolated GUI output. |
| `tools/validate_phase5e.py` | `docs/PHASE5E_PERFORMANCE_UI.md` | Audit Phase 5E safety and GUI evidence and generate its report. |
| `tools/verify_phase25_final.py` | `docs/VALIDATION_0.3.6.md` | Verify the Phase 2.5 migration and two rescans with backup and identity checks. |

## Archived historical tools

These 3 one-off phase investigation and report scripts in `tools/archive/` have no references from root `.cmd` launchers, `dance_results/`, `docs/`, or `tests/`. Each script resolves the repository root at `parents[2]`.

| Script | Purpose |
| --- | --- |
| `tools/archive/build_phase5a1_report.py` | Render the completed Phase 5A.1 local investigation report from recorded evidence. |
| `tools/archive/investigate_phase25.py` | Run the read-only Phase 2.5 encoding and catalog investigation. |
| `tools/archive/phase5d2_report.py` | Build the Phase 5D.2 report from completed audits and isolated test evidence. |

## Regenerating the inventory

Run this command from the repository root to list and count all Python scripts in `tools/` and `tools/archive/`.

```powershell
python -X utf8 -c "from pathlib import Path; root = Path('tools'); active = sorted(p.name for p in root.glob('*.py')); archived = sorted(p.name for p in (root / 'archive').glob('*.py')); print(f'root={len(active)} archive={len(archived)} total={len(active) + len(archived)}')"
```

# Tools

This directory holds 55 Python utility scripts. There are 44 scripts at the `tools/` root and 11 unreferenced historical scripts in `tools/archive/`.

## Active operational tools

These 5 scripts in `tools/` are referenced by root `.cmd` launchers, `AGENTS.md`, or automated tests in `tests/`.

| Script | Entry point or callers | Purpose |
| --- | --- | --- |
| `tools/note_conflicts.py` | `tests/test_round27.py`, `docs/OCR_REGRESSION.md` | Check read-only catalog provenance and CSV conflicts against confirmed results. |
| `tools/ocr_regression.py` | `OCRRegression.cmd`, `AGENTS.md`, `tests/test_ocr_regression.py`, `tests/test_pack_selection.py`, `tests/test_round25_ocr.py`, `docs/OCR_REGRESSION.md` | Run the fixed static OCR exam and compare scores against the recorded baseline. |
| `tools/replay_ocr_failures.py` | `tests/test_round25_ocr.py`, `docs/OCR_REGRESSION.md` | Replay local diagnostic JSON logs without images, OCR, or database writes. |
| `tools/replay_realplay3.py` | `tests/test_round26.py`, `docs/OCR_REGRESSION.md` | Replay saved session 3 monitor evidence without modifying the catalog or snapshots. |
| `tools/selection_acceptance.py` | `tests/test_bpm_selection.py`, `tools/phase5f_live.py`, `tools/validate_bpm_roi.py`, `docs/PHASE5F1_BPM_ROI.md` | Evaluate strict metadata readiness for live acceptance checks. |

## Documented validation tools

These 39 scripts remain in `tools/` because documentation in `docs/` references their module paths directly.

| Script | Referenced by | Purpose |
| --- | --- | --- |
| `tools/append_phase5b_motion_fixtures.py` | `docs/PHASE5B_LAMPS.md` | Add motion fixtures to the generated Phase 5B isolated test directory. |
| `tools/audit_phase5c1.py` | `docs/PHASE5C1_RESULT_PRIORITY.md` | Run a read-only legacy MAX and record count audit. |
| `tools/collect_monitor_status.py` | `docs/PHASE4B_MONITOR.md` | Collect local monitor validation status without game input or per-frame images. |
| `tools/monitor_capture_probe.py` | `docs/PHASE4B_MONITOR.md` | Probe WGC and Win32 capture against a local image window. |
| `tools/phase4b_report.py` | `docs/PHASE4B_MONITOR.md` | Assemble Phase 4B monitor evidence and verify production data stays unchanged. |
| `tools/phase4c_report.py` | `docs/PHASE4C_RESULTS.md` | Summarize measured Phase 4C static replay evidence. |
| `tools/phase5c_gui.py` | `docs/PHASE5C_AUTOMATION.md` | Run the isolated Phase 5C GUI harness with read-only screenshots. |
| `tools/phase5c1_gui.py` | `docs/PHASE5C1_RESULT_PRIORITY.md` | Replay original screenshots on an isolated Phase 5C.1 catalog copy. |
| `tools/phase5c1_real_ocr.py` | `docs/PHASE5C1_RESULT_PRIORITY.md` | Rerun OCR on three unchanged Phase 5C.1 result screenshots. |
| `tools/phase5c2_gui.py` | `docs/PHASE5C2_CUSTOM_MAX.md` | Replay original screenshots on an isolated Phase 5C.2 catalog copy. |
| `tools/phase5c2_real_ocr.py` | `docs/PHASE5C2_CUSTOM_MAX.md` | Rerun OCR on three unchanged Phase 5C.2 result screenshots. |
| `tools/phase5d_benchmark.py` | `docs/PHASE5D_DOWNLOADS_RECENT.md` | Benchmark SONG directory scans into an isolated SQLite copy. |
| `tools/phase5d_gui.py` | `docs/PHASE5D_DOWNLOADS_RECENT.md` | Run screenshot replay and synthetic download fixtures on an isolated catalog. |
| `tools/phase5d2_gui.py` | `docs/PHASE5D2_INDEPENDENT_BESTS.md` | Replay read-only records and generated submission cases in an isolated Phase 5D.2 GUI. |
| `tools/phase5d2_validate.py` | `docs/PHASE5D2_INDEPENDENT_BESTS.md` | Audit the Phase 5D.2 production migration without creating gameplay records. |
| `tools/phase5e_gui.py` | `docs/PHASE5E_PERFORMANCE_UI.md`, `tools/phase5f_gui.py`, `tools/validate_phase5e.py` | Generate isolated Phase 5E GUI fixtures outside the formal database. |
| `tools/phase5f_gui.py` | `docs/PHASE5F_VALIDATION.md` | Generate isolated Phase 5F GUI acceptance fixtures. |
| `tools/phase5f_gui_audit.py` | `docs/PHASE5F_VALIDATION.md` | Audit and retry a generated HTTP submission while keeping production read-only. |
| `tools/phase5f_live.py` | `docs/PHASE5F_VALIDATION.md`, `docs/PHASE5F1_OCR.md`, `docs/PHASE5F1_BPM_ROI.md` | Run passive real-window validation in a separate SQLite and monitor tree. |
| `tools/phase5f_replay.py` | `docs/PHASE5F_VALIDATION.md` | Replay recorded pre-play evidence with a simulated PLAYING step. |
| `tools/phase5f_report.py` | `docs/PHASE5F_VALIDATION.md` | Produce the final Phase 5F read-only production audit and acceptance report. |
| `tools/phase5f_validate.py` | `docs/PHASE5F_VALIDATION.md` | Run repeatable Phase 5F observations without writing production data. |
| `tools/phase5f1_probe.py` | `docs/PHASE5F1_OCR.md` | Run pixel-only numeric ROI experiments on unchanged screenshots. |
| `tools/prepare_phase5b_gui.py` | `docs/PHASE5B_LAMPS.md` | Create synthetic Phase 5B review fixtures in an isolated catalog copy. |
| `tools/validate_bpm_roi.py` | `docs/PHASE5F1_BPM_ROI.md` | Run actual-model BPM ROI regression without live capture or submission. |
| `tools/validate_monitor_images.py` | `docs/PHASE4B_MONITOR.md`, `docs/PHASE4C_RESULTS.md` | Run monitor OCR on original PNGs and record accuracy and timing. |
| `tools/validate_multiplayer_review.py` | `docs/PHASE4C_MULTIPLAYER.md` | Run screenshot OCR and directory rescan checks on a SQLite copy. |
| `tools/validate_phase4a.py` | `docs/PHASE4A_OCR.md`, `docs/VALIDATION.md` | Validate Phase 4A OCR results independently of claimed metric totals. |
| `tools/validate_phase5a.py` | `docs/PHASE5A_SUBMISSIONS.md` | Run Phase 5A catalog copy rehearsals with saved screenshot replays. |
| `tools/validate_phase5a1.py` | `docs/PHASE5A1_NOTES.md` | Investigate original screenshots on an isolated SQLite and session copy. |
| `tools/validate_phase5b.py` | `docs/PHASE5B_LAMPS.md` | Run the read-only final audit for the Phase 5B GUI exercise and catalog. |
| `tools/validate_phase5c.py` | `docs/PHASE5C_AUTOMATION.md` | Run read-only Phase 5C production preservation audits. |
| `tools/validate_phase5c1.py` | `docs/PHASE5C1_RESULT_PRIORITY.md` | Verify Phase 5C.1 production preservation and the isolated GUI experiment. |
| `tools/validate_phase5c2.py` | `docs/PHASE5C2_CUSTOM_MAX.md` | Verify Phase 5C.2 production preservation and the isolated GUI experiment. |
| `tools/validate_phase5d.py` | `docs/PHASE5D_DOWNLOADS_RECENT.md` | Audit Phase 5D production preservation, refresh evidence, and isolated GUI output. |
| `tools/validate_phase5e.py` | `docs/PHASE5E_PERFORMANCE_UI.md` | Audit Phase 5E safety and GUI evidence and generate its report. |
| `tools/validate_phase5f1.py` | `docs/PHASE5F1_OCR.md` | Run Phase 5F.1 original PNG regression and read-only formal-data audit. |
| `tools/validate_results.py` | `docs/PHASE4C_RESULTS.md` | Evaluate Phase 4C real images and rehearse result saves on a SQLite copy. |
| `tools/verify_phase25_final.py` | `docs/VALIDATION_0.3.6.md` | Verify the Phase 2.5 migration and two rescans with backup and identity checks. |

## Archived historical tools

These 11 one-off phase, round, and realplay scripts in `tools/archive/` have no references from root `.cmd` launchers, `dance_results/`, `docs/`, or `tests/`. Each script resolves the repository root at `parents[2]`.

| Script | Purpose |
| --- | --- |
| `tools/archive/build_phase5a1_report.py` | Render the completed Phase 5A.1 local investigation report from recorded evidence. |
| `tools/archive/investigate_phase25.py` | Run the read-only Phase 2.5 encoding and catalog investigation. |
| `tools/archive/phase5d1_gui.py` | Prepare and serve the Phase 5D.1 isolated compact-download GUI fixture. |
| `tools/archive/phase5d2_report.py` | Build the Phase 5D.2 report from completed audits and isolated test evidence. |
| `tools/archive/replay_realplay4.py` | Replay session 4 monitor evidence through tracking, review, and disposable submits. |
| `tools/archive/replay_realplay5.py` | Replay session 5 folders and saved failures on disposable database copies. |
| `tools/archive/replay_realplay6.py` | Replay session 6 with counterfactual lost-selection probes. |
| `tools/archive/round32_session8_replay.py` | Replay round 32 session 8 kept-selection cases on scratch copies. |
| `tools/archive/round33_category_replay.py` | Replay round 33 result OCR with counterfactual category evidence. |
| `tools/archive/round34_jp_replay.py` | Replay round 34 two-frame Japanese result OCR with recorded context. |
| `tools/archive/round35_multiplayer_replay.py` | Replay round 35 multiplayer result OCR with reconstructed room controls. |

## Regenerating the inventory

Run this command from the repository root to list and count all Python scripts in `tools/` and `tools/archive/`.

```powershell
python -X utf8 -c "from pathlib import Path; root = Path('tools'); active = sorted(p.name for p in root.glob('*.py')); archived = sorted(p.name for p in (root / 'archive').glob('*.py')); print(f'root={len(active)} archive={len(archived)} total={len(active) + len(archived)}')"
```

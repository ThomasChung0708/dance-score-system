# SQLite Schema 12 資料模型

應用版本 `1.2.0`，SQLite `PRAGMA user_version = 12`（`SCHEMA_VERSION = 12`），`PRAGMA application_id = 0x44414E43`，離線報告 JSON `schema_version = 5`。預設資料庫位置為 `data/library.sqlite3`（執行 `DanceScore.exe` 時位於執行檔旁的 `data` 資料夾，從原始碼執行時位於專案目錄的 `data` 資料夾），禁止放在任何 `SONG` 歌曲目錄內。檔案型可寫連線啟用 `PRAGMA journal_mode = WAL` 與 `PRAGMA busy_timeout = 10000`；唯讀連線透過 `open_readonly_connection` 開啟 `mode=ro`、`PRAGMA busy_timeout = 10000` 與 `PRAGMA query_only = ON`。

Schema 12 包含 13 張資料表、1 個 view（`difficulty_bests`）、8 個明確索引與 8 個觸發器。執行下列命令可重新從 `LibraryDatabase` 列出目前 schema 物件：

```powershell
@'
import tempfile
from pathlib import Path
from dance_results.database import LibraryDatabase

with tempfile.TemporaryDirectory() as tmp:
	with LibraryDatabase(Path(tmp) / 'schema.sqlite3') as lib:
		c = lib.connection
		print('user_version:', c.execute('PRAGMA user_version').fetchone()[0])
		print('journal_mode:', c.execute('PRAGMA journal_mode').fetchone()[0])
		print('busy_timeout:', c.execute('PRAGMA busy_timeout').fetchone()[0])
		for kind in ('table', 'view', 'index', 'trigger'):
			rows = c.execute(
				"SELECT name, tbl_name FROM sqlite_master WHERE type=? AND name NOT LIKE 'sqlite_%' ORDER BY name",
				(kind,),
			).fetchall()
			print(f'{kind} ({len(rows)}):', [r[0] for r in rows])
'@ | python -X utf8 -
```

```mermaid
erDiagram
    library_roots ||--o{ packs : contains
    library_roots ||--o{ songs : identifies
    library_roots ||--o{ scan_runs : records
    packs o|--o{ songs : contains
    songs ||--o{ song_sources : title_sources
    songs ||--o{ game_difficulties : observed
    songs ||--o| official_song_sources : official_identity
    official_import_runs ||--o{ official_song_sources : provenance
    songs ||--o{ song_title_aliases : display_names
    songs o|--o{ play_records : uncharted_custom_result
    game_difficulties o|--o{ play_records : confirmed_chart_result
    play_sessions ||--o| play_records : final_result
    song_sources ||--o{ source_raw_snapshots : preserves
```

## 資料表一覽（13 張）

### 歌曲庫與來源（7 張）

| 資料表 | 主鍵與主要欄位 | 規則 |
|---|---|---|
| `library_roots` | `root_id`, `path`, `path_key`, `created_at`, `root_kind` | `root_kind` 區分 `filesystem`（磁碟 `SONG` 根目錄或外部歌快取根）與 `official_catalog`（`official://dance_online/K`）。 |
| `packs` | `pack_id`, `root_id`, `relative_path`, `path_key`, `name`, `pack_type` | `(root_id, path_key)` 唯一。`pack_type` 為 `normal` 或 `multiplayer_download`（`connect`）。 |
| `songs` | `song_id`, `root_id`, `pack_id`, `relative_folder`, `folder_key`, `storage_group`, `source_type`, `latest_title`, `saved_title`, `latest_status`, `payload_json`, `is_present`, `last_seen_scan_id`, `created_at`, `folder_name`, `artist`, `source_format`, `format_status` | `(root_id, folder_key)` 唯一。`source_type` 為 `official`、`custom` 或 `unknown`。重掃與同步只更新既有資料，不使用 `DELETE` 或 `INSERT OR REPLACE`。 |
| `song_sources` | `source_id`, `song_id`, `relative_path`, `path_key`, `format`, `latest_sha256`, `saved_title`, `saved_subtitle`, `saved_artist`, `latest_status`, `payload_json`, `is_present`, `last_seen_scan_id` | `(song_id, path_key)` 唯一。`format` 僅允許 `sm`、`dwi`、`osu`。原始欄位、編碼、診斷與上次可靠值保存於此。 |
| `source_raw_snapshots` | `snapshot_id`, `source_id`, `sha256`, `raw_data`, `reason`, `first_scan_id` | `(source_id, sha256)` 唯一。保留非 UTF-8 舊編碼或未知編碼檔案的原始 bytes，不輸出到 HTML 或 JSON。 |
| `song_title_aliases` | `alias_id`, `song_id`, `display_title`, `source`, `confirmed` | `(song_id, display_title, source)` 唯一。`source` 為 `game_screen` 或 `manual`。同一顯示名稱可對應多首不同歌曲。 |
| `scan_runs` | `scan_id`, `root_id`, `started_at`, `finished_at`, `scopes_json`, `complete`, `report_json` | 保存歷次磁碟掃描的範圍、完整旗標與快照。 |

`SongFolder` 是自製歌曲的識別單位。歌名、Artist、BPM 或檔案雜湊相同時，不跨資料夾合併。`latest_title` 保存最新一次讀取結果（可為 `NULL`），`saved_title` 只在名稱可靠且來源一致時更新。`SM` 與 `DWI` 共存時 `source_format` 為 `NULL`、`format_status` 為 `mixed`，不拆歌。同時包含 `osu` 與 `sm` 或 `dwi` 時標記 `SOURCE_FORMAT_REVIEW` 供人工檢查。

### 官方目錄（2 張）

| 資料表 | 主鍵與主要欄位 | 規則 |
|---|---|---|
| `official_import_runs` | `import_id`, `catalog_key`, `source_name`, `csv_sha256`, `encoding`, `imported_at`, `summary_json` | `(catalog_key, csv_sha256)` 唯一。記錄每次官方 `song_table.csv` 匯入來源與統計。 |
| `official_song_sources` | `official_source_id`, `song_id`, `catalog_key`, `mode`, `file_id`, `gn`, `bpm_raw`, `raw_row_json`, `csv_record_number`, `import_id` | `song_id` 唯一，`mode` 固定為 `K`。`(catalog_key, mode, file_id, gn)` 與 `(catalog_key, mode, gn)` 皆唯一。只關聯 `source_type = 'official'`、`pack_id IS NULL` 且 `root_kind = 'official_catalog'` 的歌曲。 |

### 遊戲難度（1 張）

| 欄位 | 規則 |
|---|---|
| `difficulty_id` | 穩定主鍵（Schema 2 由舊 `charts.chart_id` 改名，既有 ID 不變）。 |
| `song_id` | 外鍵參照 `songs(song_id)`（`ON DELETE RESTRICT`）。 |
| `difficulty` | 只允許 `EASY`、`NORMAL`、`HARD`。`(song_id, difficulty)` 唯一。 |
| `game_level` | 可為 `NULL`，已知時須 `>= 0`。不可直接填入 `.sm`、`.dwi` 或 `.osu` 內的難度數字。 |
| `level_source` | 允許 `game_screen`、`manual`、`official_csv` 或 `NULL`。 |
| `total_notes` | 可為 `NULL`，已知時須 `> 0`。 |
| `notes_source` | 允許 `game_screen`、`completed_judgment_sum`、`manual`、`official_csv` 或 `NULL`。必須與 `total_notes` 同時為空或同時有值。 |
| `notes_verified` | 預設 `0`。`total_notes` 為 `NULL` 時不可為 `1`。 |

一首歌可有 0 至 3 列 `game_difficulties`。缺少難度列代表尚未觀測，不代表該譜面不存在。遊戲資料夾模式同步 `song_table.csv`、`external_song_cache.json` 或 `results.jsonl` 時，會依遊戲提供的數值建立或更新難度資料。手動編輯自製曲難度時，來源標記為 `manual`。

### 遊玩場次與正式成績（2 張）

| 資料表 | 主鍵與主要欄位 | 規則 |
|---|---|---|
| `play_sessions` | `session_id`, `player_name`, `account_label`, `play_mode`, `is_host`, `source_type`, `difficulty_mode`, `local_difficulty`, `local_game_level`, `host_result_level`, `display_song_title`, `display_pack_name`, `room_status`, `player_status`, `evidence_json` | `play_mode` 為 `single` 或 `multiplayer`（單人時 `is_host` 必須為 `NULL`）。本人難度與 LV 跟 HOST 結算 LV 分開保存。 |
| `play_records` | `record_id`, `song_id`, `session_id`, `difficulty_id`, `played_at`, `completion_status`, `perfect`, `cool`, `bad`, `miss`, `ex_score`, `max_score`, `percentage`, `lamp_status`, `total_notes`, `notes_source`, `match_status`, `validation_status`, `evidence_json`, `game_level`, `max_combo`, `game_score`, `max_difference`, `grade`, `screenshot_path`, `screenshot_sha256`, `review_id`, `review_revision`, `confirmed_at`, `confirmation_method`, `submission_hash` | 每個 `session_id` 最多一筆結果。`CHECK(match_status = 'pending' OR difficulty_id IS NOT NULL OR song_id IS NOT NULL)`。Schema 11 允許已確認的自製曲成績直接透過 `song_id` 綁定（此時 `difficulty_id IS NULL`），不須偽造目錄譜面列。 |

`play_records` 內建以下資料表層級檢查：

- `ex_score = 2 * perfect + cool`、`max_score = 2 * total_notes`、`ex_score <= max_score`。
- `percentage` 與 `100.0 * ex_score / max_score` 誤差小於 `0.000001`。
- `completion_status = 'FAILED'` 時 `lamp_status` 只能是 `FAILED` 或 `NULL`；`COMPLETED` 時只能是 `ACP`、`AC`、`CLEAR` 或 `NULL`。
- `validation_status = 'verified'` 時須具備完整 P、C、B、M、`ex_score` 與合法 `lamp_status`，且正常完成時的燈號須與判定數一致（`ACP` 為 `perfect > 0` 且其餘為 0，`AC` 為 `bad = 0` 且 `miss = 0`，其餘為 `CLEAR`）。
- 正式提交（`review_id IS NOT NULL`）只接受 `confirmation_method` 為 `manual_review`、`manual_note_exception` 或 `verified_auto`。

### Schema 遷移紀錄（1 張）

| 資料表 | 主鍵與主要欄位 | 規則 |
|---|---|---|
| `schema_migrations` | `version`, `applied_at`, `backup_path`, `audit_json` | 每個已套用版本保存一列，記錄備份路徑與遷移前後逐表雜湊稽核結果。 |

## 索引一覽（8 個）

| 索引名稱 | 資料表 | 欄位與條件 |
|---|---|---|
| `songs_pack_index` | `songs` | `(pack_id)` |
| `sources_song_index` | `song_sources` | `(song_id)` |
| `scan_runs_root_index` | `scan_runs` | `(root_id, scan_id)` |
| `records_difficulty_index` | `play_records` | `(difficulty_id)` |
| `records_song_index` | `play_records` | `(song_id)` |
| `aliases_song_index` | `song_title_aliases` | `(song_id)` |
| `records_review_unique` | `play_records` | `UNIQUE (review_id) WHERE review_id IS NOT NULL` |
| `records_played_at_index` | `play_records` | `(played_at DESC, record_id DESC)` |

## 觸發器一覽（8 個）

| 觸發器名稱 | 資料表 | 時機 | 強制規則 |
|---|---|---|---|
| `record_requires_result_insert` | `play_records` | `BEFORE INSERT` | 對應的 `play_sessions` 必須為 `room_status = 'result'`，且 `player_status` 與 `completion_status` 一致（`completed` 或 `failed`）。禁止在 `failed_waiting`、`quit`、`disconnected`、`interrupted` 時寫入成績。 |
| `record_requires_result_update` | `play_records` | `BEFORE UPDATE` | 同上，防止更新後與場次狀態矛盾。 |
| `session_preserves_result` | `play_sessions` | `BEFORE UPDATE` | 已有 `play_records` 的場次禁止改動 `room_status` 或 `player_status` 使其與成績矛盾。 |
| `official_source_requires_official_song` | `official_song_sources` | `BEFORE INSERT` | 只能指向 `source_type = 'official'`、`pack_id IS NULL` 且所屬根目錄為 `official_catalog` 的歌曲。 |
| `formal_record_valid_insert` | `play_records` | `BEFORE INSERT` | 驗證正式提交（`review_id IS NOT NULL`）的判定、EX、MAX、截圖或同步雜湊、難度或自製曲身分綁定、`custom-judged-v1` 規則與跨場次判定總數衝突。 |
| `formal_record_valid_update` | `play_records` | `BEFORE UPDATE` | 與 `formal_record_valid_insert` 相同的正式提交驗證。 |
| `formal_record_immutable` | `play_records` | `BEFORE UPDATE` | `OLD.review_id IS NOT NULL` 時禁止任何更新，確保正式成績不可改寫。 |
| `formal_record_preserve` | `play_records` | `BEFORE DELETE` | `OLD.review_id IS NOT NULL` 時禁止刪除，確保正式成績永久保留。 |

## `difficulty_bests` View

`difficulty_bests` 在查詢時即時計算各譜面的最高 EX（`highest_ex_score`）與最佳燈號（`best_clear_lamp`），不在資料表內快取彙總結果：

- 涵蓋所有 `game_difficulties` 列，並聯集 Schema 11 以 `play_records.song_id` 直接綁定自製曲（`difficulty_id IS NULL`、`evidence_json` 含 `EASY`、`NORMAL` 或 `HARD`）且尚無對應 `game_difficulties` 列的譜面。
- `highest_ex_score` 與 `best_clear_lamp` 完全獨立計算。具備完整 EX 算術與身分證據的 `FAILED` 紀錄可以刷新 `highest_ex_score`，不影響清除燈號。
- `best_clear_lamp` 依 `ACP > AC > CLEAR > FAILED > UNPLAYED` 排序。`lamp_status IS NULL`（例如基準衝突待確認）不參與燈號排名。
- `evidence_json` 中 `$.comparison.eligible = 0` 的紀錄（例如同譜面出現不同判定總數）暫停計入最佳成績與燈號。
- 正式制度（`scoring_version` 為 `iidx-v1`、`iidx-v2-independent-max` 或 `custom-judged-v1`）一旦存在已驗證紀錄，該譜面不再使用無 `review_id` 的早期舊資料回退。
- 最佳成績與燈號跨暱稱與帳號共用。每筆 `play_sessions` 仍保留原始 `player_name` 與 `account_label`。

## 計分制度、遊戲資料夾同步與舊版 OCR 資料保留

- `dance_results/game_sync.py` 是目前唯一的成績寫入來源，負責讀取 `song_table.csv`、`external_song_cache.json` 與所選角色的 `results.jsonl`。
- Schema 12 刻意保留舊版 OCR 時期的欄位（`screenshot_path`、`screenshot_sha256`、`review_id`、`review_revision`、`confirmation_method`、`submission_hash`、`confirmed_at`）以及既有允許值（`confirmation_method` 的 `'manual_review'`、`'manual_note_exception'` 與 `scoring_version = 'custom-judged-v1'`），不做破壞性資料庫遷移，確保既有歷史 OCR 成績繼續通過正式成績觸發器並正確計入 `difficulty_bests` view。
- `game_sync.py` 寫入每行成績時，會以該行的 SHA-256 寫入合成欄位值（`review_id = 'game-log:<sha256>'`、`screenshot_path = '<results.jsonl>#<offset>'`、`screenshot_sha256 = <sha256>`、`confirmation_method = 'verified_auto'`），既作為逐行去重的冪等鍵，也滿足同一套正式成績與不可變觸發器約束。
- `custom-judged-v1`（舊版 OCR 紀錄使用）在正常完成時以 `judged_total = perfect + cool + bad + miss` 計算自訂 `max_score = 2 * judged_total`，並以 `ex_score = 2 * perfect + cool` 計分。`FAILED` 不以部分判定推算完整 MAX。遊戲同步新寫入的成績一律依 `chartJudged` 以 `iidx-v2-independent-max` 計分。
- 同一批次有新成績匯入前會建立並驗證 `data/backups/library.pre-game-sync.*.sqlite3` 備份（使用 `PRAGMA journal_mode = DELETE` 保持單檔快照，自動保留最新 10 份；資料庫備份資料夾內若有舊版 OCR 時期留下的 `pre-submit` 備份不受影響）。
- 舊版 OCR 成績的截圖若仍存放在 `data\monitor\sessions` 且通過 SHA-256 驗證，歷史成績詳情頁仍可透過 `/api/history/image` 檢視；由 `game_sync.py` 寫入的 `game-log:` 紀錄沒有截圖。

## WAL 模式與手動還原備份

### 手動還原備份步驟

備份檔案（`data/backups/<backup>.sqlite3`）為 `DELETE` 模式的單檔快照，但使用中的 `library.sqlite3` 採 SQLite WAL 模式，同目錄下可能存在 `library.sqlite3-wal` 與 `library.sqlite3-shm`。手動還原時請務必依序執行：

1. 先完全關閉 DanceScore，確認沒有任何連線正在使用資料庫。
2. 若 `library.sqlite3` 旁存在 `library.sqlite3-wal` 或 `library.sqlite3-shm`，先將這兩個檔案刪除。
3. 最後再將 `data/backups/<backup>.sqlite3` 複製覆蓋 `library.sqlite3`。

若未先刪除舊的 `library.sqlite3-wal`，下次開啟時 SQLite 會把殘留的 WAL 紀錄重放到剛還原的備份檔上，導致還原失效並混入新舊資料。

### WAL 資料夾需求

- 請將 `data/` 放在本機磁碟上，勿直接從 SMB／NAS 等網路磁碟執行（SQLite WAL 共享記憶體鎖定不支援網路檔案系統）。
- 資料庫所在資料夾必須具備建立檔案的權限，以供 SQLite 建立 `-wal` 與 `-shm` 檔案。若既有資料庫尚未切換為 WAL 且資料夾不允許建立新檔，程式會保留原本的 journal 模式；若資料庫已啟用 WAL 但資料夾權限不足，開啟時會回報明確的權限錯誤訊息。

## Migration 歷程（Schema 1 至 12）

新建立的空資料庫在 `LibraryDatabase.__init__` 中從 Schema 1 依序套用全部遷移至 Schema 12，完成後對檔案型可寫資料庫啟用 `PRAGMA journal_mode = WAL`。既有資料庫開啟時會依序逐版升級，每一步皆在獨立交易內執行：

1. 檢查 `PRAGMA application_id`、`PRAGMA user_version`、`PRAGMA quick_check` 與 `PRAGMA foreign_key_check`。不支援的版本立即停止，不覆寫或重建。
2. 執行 `BEGIN IMMEDIATE` 鎖定寫入，並從獨立唯讀連線（`open_readonly_connection`）以 SQLite backup API 建立並驗證備份。
3. 執行 DDL 與資料遷移，以遷移前後逐表資料雜湊稽核確認既有 ID 與歷史資料未遭意外修改。
4. 完整性檢查通過後寫入 `schema_migrations` 與新的 `PRAGMA user_version` 並提交。任何錯誤（包含中斷）一律回滾。唯讀開啟（`read_only=True`）遇到舊版 schema 時只報錯提示，不執行遷移。

| 遷移 | 備份前綴 | 主要變更 |
|---|---|---|
| `1 -> 2` | `pre-v2` | `charts` 改名為 `game_difficulties`（`chart_id` 改名為 `difficulty_id`），新增 `song_title_aliases`、`source_raw_snapshots`、`play_sessions`、`play_records`、`schema_migrations`、`difficulty_bests` view 與場次結果觸發器。 |
| `2 -> 3` | `pre-v3` | 新增 `packs.pack_type`（掛接 `connect` 為 `multiplayer_download`）與 `song_sources.saved_artist`。 |
| `3 -> 4` | `pre-v4` | 重建 `game_difficulties` 以在 `level_source` 與 `notes_source` 加入 `manual`，保留既有 ID 與所有歷史。 |
| `4 -> 5` | `pre-v5` | 新增 `library_roots.root_kind`、`official_import_runs`、`official_song_sources` 與 `official_source_requires_official_song` 觸發器，並擴充 `game_difficulties` 接受 `official_csv`。 |
| `5 -> 6` | `pre-v6` | 為 `play_records` 新增正式提交快照欄位（`game_level`、`max_combo`、`game_score`、`max_difference`、`grade`、`screenshot_path`、`screenshot_sha256`、`review_id`、`review_revision`、`confirmed_at`、`confirmation_method`、`submission_hash`），新增 `records_review_unique`、`records_played_at_index` 與 4 個正式提交觸發器。 |
| `6 -> 7` | `pre-v7` | 更新正式驗證觸發器與 `difficulty_bests`，支援 `manual_note_exception` 與 `verified_auto`。 |
| `7 -> 8` | `pre-v8` | 將已確認判定與獨立驗證的 MAX 分離，更新正式驗證觸發器與 `difficulty_bests`，既有紀錄與最佳值不變。 |
| `8 -> 9` | `pre-v9` | 加入 `custom-judged-v1` 自訂 MAX 驗證與跨場次判定總數衝突保護，依計分制度隔離最佳排名。 |
| `9 -> 10` | `pre-v10-independent-bests` | 改寫 `difficulty_bests` 使最高 EX 與最佳燈號完全獨立，允許具備完整 EX 證據的 `FAILED` 刷新 EX。 |
| `10 -> 11` | `pre-v11-song-results` | 重建 `play_records` 新增可空外鍵 `song_id`，放寬 `CHECK` 允許無目錄譜面的自製曲確認成績，並更新正式驗證觸發器與 `difficulty_bests`。 |
| `11 -> 12` | `pre-v12-song-index` | 新增 `play_records(song_id)` 索引 `records_song_index`，並以明確的權威 SQL 重建 `difficulty_bests` view 與 `formal_record_valid_*` 觸發器（規則與 Schema 11 一致）。 |

## 編碼與重掃交易規則

- 歌曲檔案掃描直接支援 UTF-8、UTF-8 BOM 與 UTF-16 BOM。CP932、Big5 與 CP950 僅在使用 `--legacy-encoding` 明確指定時套用，不自動猜測。
- 整檔解碼失敗時，原始 bytes 保存於 `source_raw_snapshots`，並逐欄位嚴格讀取 Title、Subtitle 與 Artist。有效的 UTF-8 名稱優先保留，不被舊編碼覆蓋。
- 單次掃描在一個 `BEGIN IMMEDIATE` 交易內完成登錄 `scan_runs`、更新 `songs` 與 `song_sources`、保存原始快照與標記缺失，任一步失敗全部回滾。
- 只有未中止、無目錄讀取錯誤且未略過連結的完整掃描，才會將範圍內消失的來源標記為 `is_present = 0`。標記缺失不刪除歌曲身分、難度或遊玩紀錄。相同路徑再次出現時恢復原 ID。

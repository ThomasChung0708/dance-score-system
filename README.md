繁體中文 | [日本語](README.ja.md)

# 熱舞 Online 個人成績單與成長履歷

版本 `0.15.2`，資料庫為 SQLite Schema 12（13 張資料表、`difficulty_bests` view、8 個索引與 8 個觸發器，啟用 WAL 模式）。

初次安裝請先閱讀 [使用手冊](docs/USER_GUIDE.md) 或 [朋友安裝與使用說明](docs/FRIEND_SETUP.md)。

## 使用 DanceScore.exe（推薦，免安裝 Python）

1. 到 [Releases 下載頁](https://github.com/ThomasChung0708/dance-score-system/releases/latest) 下載 `DanceScore.exe`，放進獨立的空資料夾（例如 `D:\DanceScore`）後雙擊開啟。
2. 首次執行若 Windows 顯示安全警告，點選「其他資訊」再按「仍要執行」（執行檔沒有數位簽章）。本機網頁會自動開啟，使用期間請保持黑色命令視窗開啟。
3. 在網頁右上點選 **遊戲資料夾**，貼上包含 `dance.exe` 的資料夾路徑，按 **儲存並同步**。
4. 在 **角色** 下拉選單選擇自己的角色。
5. 照常打歌。每首結束後，工具每 3 秒自動讀取遊戲寫出的成績紀錄並更新網頁。

遊戲資料夾模式的檔案與儲存規則如下：

- 讀取 `dance_Data\StreamingAssets\song_table.csv`（官方 K 模式歌單）、`<DATA>\CACHE\external_song_cache.json`（外部歌曲與歌包快取）與 `<DATA>\PROFILE\...\<角色>\results.jsonl`（每場結算紀錄）。詳細格式見 [遊戲資料夾模式](docs/GAME_RESULTS.md)。
- 資料庫存放在 `DanceScore.exe` 旁的 `data\library.sqlite3`。請自行備份 `data` 資料夾，不要分享給他人。更新版本時只替換 `DanceScore.exe` 並保留 `data`。
- 網頁提供三個主要頁面：歌曲庫（`/`）、歷史成績（`/history`）與遊玩次數（`/plays`）。背景有新成績寫入時，各頁面自動刷新分數、燈號與成長履歷並顯示通知卡片。
- `DanceScore.exe` 不含 OCR 套件。自行打包執行檔時，使用 Python 3.11 雙擊 `BuildExe.cmd`，產物會輸出在 `dist\DanceScore.exe`。

## 計分、燈號與最佳成績規則

正常完成且判定與歌曲身分已確認時，系統使用下列規則計算成績：

- `judged_total = Perfect + Cool + Bad + Miss`
- `EX Score = Perfect * 2 + Cool`
- 自訂 MAX（`custom-judged-v1`）為 `judged_total * 2`，與遊戲官方原生 MAX 定義分開標示。
- 距離 MAX 差距在 0 至 150 內顯示 `MAX -差值`，超過 150 顯示百分比（兩位小數）。

最佳成績與保護規則如下：

- **My Best Score** 與 **Best Clear Lamp** 完全獨立計算。具備完整 EX 證據的 `FAILED` 紀錄可以刷新最高 EX，不會覆蓋通關燈號。
- 最佳燈號排序為 `ACP > AC > CLEAR > FAILED > UNPLAYED`。`FAILED` 不會由部分判定推算完整 MAX，未知時保持 `NULL`。
- 同一歌曲與難度出現不同的 `judged_total` 時，系統保留原始紀錄，將該筆燈號設為 `PENDING` 並暫停該譜面的跨場次比較與最佳刷新。
- 每次正式成績提交或遊戲同步批次寫入前，系統自動建立 SQLite 備份（保留最新 10 份），正式成績受資料表觸發器保護不可修改或刪除。
- 歌曲庫的 **Recent Update** 列出最新 30 個首次建立或嚴格刷新 My Best 的歌曲與難度。歷史成績頁支援歌名與歌手搜尋、難度與燈號篩選，並可檢視原始結算證據。

## 從原始碼執行

從原始碼執行需要 Python 3.10 以上（含 tkinter，核心 GUI 不需額外第三方套件）。資料預設存放在專案目錄的 `data\library.sqlite3`。從原始碼切換到 `DanceScore.exe` 時，把 `data` 資料夾複製到 `DanceScore.exe` 旁即可沿用所有紀錄。

### 啟動本機網頁

雙擊 `LibraryGUI.cmd` 或執行下列命令：

```powershell
python -m dance_results.gui
```

常用選項包含 `--database <路徑>`（指定 SQLite 資料庫）、`--no-browser`（不自動開啟瀏覽器）與 `--port 8765`（指定本機連接埠）。服務只綁定 `127.0.0.1` 並要求工作階段 token。

歌曲庫介面功能如下：

- 左側依官方歌曲與自製歌曲資料夾（含 `connect` 多人下載歌包）分組瀏覽。
- 中間支援中文、日文、英文歌名、Pack 與資料夾搜尋，可依通關燈號篩選與排序，每頁顯示 60 首。
- 右側檢視歌曲詳情、個人最佳、成長履歷、原始來源資訊與各難度設定。自製曲未透過遊戲資料夾同步時，可手動編輯 `EASY`、`NORMAL`、`HARD` 的遊戲 LV 與總音符數（來源標記為 `manual`）。

### 命令列掃描與官方 CSV 匯入

設定遊戲資料夾後，官方與外部歌單會自動同步，無須手動掃描或手動匯入 CSV。需要單獨掃描 `SONG` 目錄或離線匯出報告時，仍可使用 `Start.cmd`、`ViewLibrary.cmd` 或 CLI：

```powershell
python -m dance_results --root 'D:\Dance v1.9.0-dev-be622\DATA\ADDON\SONG'
```

| 選項 | 用途 |
|---|---|
| `--choose-directory` | 開啟 `SONG` 資料夾選擇視窗 |
| `--folder` | 只掃描 `SONG` 內指定資料夾，可重複傳入 |
| `--output` | 指定離線報告輸出目錄，不可位於 `SONG` 內 |
| `--open-report` | 完成後開啟產生的 HTML 報告 |
| `--legacy-encoding cp950` | UTF-8 失敗時改用指定舊編碼解碼，不自動猜測 |
| `--database` | 指定 SQLite 檔案（預設 `data/library.sqlite3`），不可位於 `SONG` 內 |
| `--library-only` | 只讀取既有資料庫產生離線清單，不重新掃描 |

官方 `song_table.csv` 的命令列匯入入口如下（僅建立 `mode=K` 歌曲，詳細規則見 [官方匯入說明](docs/OFFICIAL_IMPORT.md)）：

```powershell
python -m dance_results.official_import --csv '.\song_table.csv'
python -m dance_results.official_import --csv '.\song_table.csv' --import
```

### OCR 監控與手動審核（僅原始碼備用流程）

遊戲資料夾模式不需 OCR。若開發或特殊情境需要使用舊版視窗監控與結算 OCR，請在獨立的 Python 3.11 OCR 環境中從原始碼執行：

- 雙擊 `MonitorGUI.cmd` 啟動監控介面，或在瀏覽器直接開啟 `/monitor` 與 `/reviews`（這兩個舊版路徑已從歌曲庫與歷史成績導覽列隱藏）。
- 雙擊 `OCRStatic.cmd` 對 `tests/專案測試圖片/` 執行靜態截圖辨識，或執行 `OCRRegression.cmd` 跑 OCR 回歸測驗。
- 監控只擷取遊戲視窗畫面，不讀取記憶體、不注入也不操作遊戲。詳細規則見 [Phase 4B 監控說明](docs/PHASE4B_MONITOR.md) 與 [Phase 5A 提交設計](docs/PHASE5A_SUBMISSIONS.md)。

## 資料庫與掃描邊界

資料庫設計為 `Pack -> Song -> GameDifficulty -> PlayRecord`（Schema 11 另支援自製曲無目錄譜面時由 `PlayRecord.song_id` 直接綁定歌曲）。完整資料表、索引、觸發器與遷移步驟見 [docs/DATABASE.md](docs/DATABASE.md)。

- 每個 `SongFolder` 是獨立歌曲，以根目錄與相對資料夾路徑識別。同名、同 Artist 或同檔案雜湊都不跨資料夾合併。
- 舊版資料庫（Schema 1 至 11）開啟時會逐版先備份並驗證雜湊再升級至 Schema 12，失敗自動回滾。
- 檔案掃描只從 `.sm`、`.dwi`、`.osu` 讀取歌名與作者，不遞迴歌曲資料夾內的子目錄，不追蹤符號連結，單檔上限 64 MiB。
- 完整掃描找不到的來源只標記 `is_present = 0`，保留歌曲 ID、難度與歷史成績。

## 測試

執行單元測試與瀏覽器 DOM 測試：

```powershell
python -X utf8 -m unittest discover -s tests
```

使用專案 OCR 虛擬環境時，改用 `.venv-ocr\Scripts\python.exe -X utf8 -m unittest discover -s tests`。OCR 靜態回歸測試執行 `OCRRegression.cmd`。

## 相關文件

- [使用手冊](docs/USER_GUIDE.md)
- [朋友安裝與使用說明](docs/FRIEND_SETUP.md)
- [遊戲資料夾模式](docs/GAME_RESULTS.md)
- [SQLite Schema 12 資料模型](docs/DATABASE.md)
- [官方 K 模式匯入說明](docs/OFFICIAL_IMPORT.md)
- [已確認需求](docs/REQUIREMENTS.md)
- [驗證紀錄](docs/VALIDATION.md)

[繁體中文](README.md) | 日本語

# 熱舞 Online 個人成績表と成長の記録

バージョン `0.15.2`、データベースは SQLite Schema 12（13 テーブル、`difficulty_bests` ビュー、8 インデックス、8 トリガー、WAL モード有効）です。

初めてセットアップする場合は、[ユーザーガイド](docs/USER_GUIDE.md)または[友人向けインストール・使用手順](docs/FRIEND_SETUP.md)をご覧ください。

## DanceScore.exe を使う（推奨、Python 不要）

1. [Releases ダウンロードページ](https://github.com/ThomasChung0708/dance-score-system/releases/latest)から `DanceScore.exe` をダウンロードし、専用の空フォルダー（例 `D:\DanceScore`）に置いてダブルクリックします。
2. 初回起動時に Windows の警告が出た場合は、「詳細情報」を押してから「実行」を押します（実行ファイルにデジタル署名はありません）。ローカルの Web ページが開きます。使用中は黒いコマンドウィンドウを閉じないでください。
3. 画面右上の **遊戲資料夾**（ゲームフォルダー）を押し、`dance.exe` のあるフォルダーのパスを貼り付けて **儲存並同步**（保存して同期）を押します。
4. **角色**（キャラクター）のドロップダウンから自分のキャラクターを選びます。
5. いつもどおりプレイします。1 曲終わるたびに、ツールが 3 秒ごとにゲームの成績ログを読み取り、ページを自動更新します。

ゲームフォルダーモードの読み込み対象と保存仕様は次のとおりです。

- `dance_Data\StreamingAssets\song_table.csv`（公式 K モード曲一覧）、`<DATA>\CACHE\external_song_cache.json`（外部曲とパックのキャッシュ）、`<DATA>\PROFILE\...\<キャラクター>\results.jsonl`（各プレイのリザルト）を読み取ります。形式の詳細は[ゲームフォルダーモード](docs/GAME_RESULTS.md)を参照してください。
- データベースは `DanceScore.exe` の隣にある `data\library.sqlite3` に保存されます。`data` フォルダーは自分でバックアップし、他の人と共有しないでください。バージョン更新時は `DanceScore.exe` だけを差し替え、`data` は残します。
- メイン画面は 3 ページです。曲ライブラリ（`/`）、履歴（`/history`）、プレイ回数（`/plays`）を用意しています。新しい成績が保存されると、各ページがスコア、ランプ、成長履歴を自動更新し、通知カードを表示します。
- `DanceScore.exe` に OCR パッケージは含まれません。自分でビルドする場合は Python 3.11 で `BuildExe.cmd` をダブルクリックします。成果物は `dist\DanceScore.exe` に出力されます。

## スコア、ランプ、ベスト記録のルール

正常終了し、判定と曲の識別情報が確認できた場合、システムは次の式で計算します。

- `judged_total = Perfect + Cool + Bad + Miss`
- `EX Score = Perfect * 2 + Cool`
- 独自 MAX（`custom-judged-v1`）は `judged_total * 2` です。ゲーム公式の MAX 定義とは分けて表示します。
- MAX との差が 0 から 150 までは `MAX -差分` を表示し、150 を超える場合はパーセント（小数点以下 2 桁）を表示します。

ベスト記録とデータ保護のルールは次のとおりです。

- **My Best Score** と **Best Clear Lamp** は完全に独立して集計します。有効な EX の根拠を持つ `FAILED` 記録は最高 EX を更新できますが、クリアランプは上書きしません。
- ベストランプの順位は `ACP > AC > CLEAR > FAILED > UNPLAYED` です。`FAILED` の部分判定から完全な MAX を推定せず、不明な場合は `NULL` を保持します。
- 同じ曲と難易度で異なる `judged_total` が発生した場合、各記録は保存したうえで該当記録のランプを `PENDING` とし、その譜面の比較とベスト更新を一時停止します。
- 正式な成績の送信前やゲーム同期のバッチ書き込み前には、SQLite バックアップを自動作成します（最新 10 件を保持）。正式記録はトリガーにより変更と削除を禁止しています。
- 曲ライブラリの **Recent Update** には、初回登録または My Best を更新した最新 30 件の曲と難易度を表示します。履歴ページでは曲名・アーティスト検索、難易度・ランプでの絞り込み、元のリザルト証拠の確認ができます。

## ソースコードから実行する

ソースコードから実行するには Python 3.10 以上（tkinter を含む）が必要です。コア GUI に追加の外部パッケージは不要です。データは既定でリポジトリ内の `data\library.sqlite3` に保存されます。ソースコードから `DanceScore.exe` へ移行する場合は、`data` フォルダーを `DanceScore.exe` の隣へコピーすると記録を引き継げます。

### ローカル Web サーバーの起動

`LibraryGUI.cmd` をダブルクリックするか、次のコマンドを実行します。

```powershell
python -m dance_results.gui
```

主なオプションは `--database <パス>`（SQLite ファイルを指定）、`--no-browser`（ブラウザーの自動起動を抑止）、`--port 8765`（ローカルポートを指定）です。サーバーは `127.0.0.1` のみにバインドし、セッショントークンを検証します。

曲ライブラリ画面の機能は次のとおりです。

- 左側で公式曲と自作の曲フォルダー（マルチプレイで自動ダウンロードされた `connect` を含む）をツリー表示します。
- 中央で中国語・日本語・英語の曲名、Pack、フォルダーを検索でき、クリアランプでの絞り込みと並び替えに対応します（1 ページ 60 曲）。
- 右側で曲の詳細、個人ベスト、成長履歴、元のソース情報、難易度設定を確認できます。ゲームフォルダー同期を使わない自作曲は、`EASY`、`NORMAL`、`HARD` のゲーム内 LV と総ノーツ数を手動編集できます（ソースは `manual` として記録されます）。

### コマンドラインスキャンと公式 CSV インポート

ゲームフォルダーを設定していれば、公式曲と外部曲の一覧は自動同期されるため、手動スキャンや手動 CSV インポートは不要です。`SONG` フォルダーの個別スキャンやオフラインレポート出力を行う場合は、`Start.cmd`、`ViewLibrary.cmd`、または CLI を使用できます。

```powershell
python -m dance_results --root 'D:\Dance v1.9.0-dev-be622\DATA\ADDON\SONG'
```

| オプション | 用途 |
|---|---|
| `--choose-directory` | `SONG` フォルダーの選択ダイアログを開く |
| `--folder` | `SONG` 内の指定フォルダーだけをスキャンする（複数指定可） |
| `--output` | オフラインレポートの出力先ディレクトリを指定する（`SONG` 内は不可） |
| `--open-report` | 完了後に生成された HTML レポートを開く |
| `--legacy-encoding cp950` | UTF-8 で読めない場合に指定した旧文字コードでデコードする（自動推測しない） |
| `--database` | SQLite ファイルを指定する（既定 `data/library.sqlite3`、`SONG` 内は不可） |
| `--library-only` | 既存データベースだけを読み取って一覧を出力し、再スキャンしない |

公式 `song_table.csv` のコマンドラインインポートは次のとおりです（`mode=K` の曲だけを作成します。詳細は[公式インポートの説明](docs/OFFICIAL_IMPORT.md)を参照してください）。

```powershell
python -m dance_results.official_import --csv '.\song_table.csv'
python -m dance_results.official_import --csv '.\song_table.csv' --import
```

### OCR 監視と手動確認（ソースコード実行時の予備機能）

ゲームフォルダーモードでは OCR を使用しません。開発や特殊な用途で旧来のウィンドウ監視とリザルト OCR を使う場合は、独立した Python 3.11 の OCR 環境でソースコードから実行します。

- `MonitorGUI.cmd` をダブルクリックして監視画面を開くか、ブラウザーで `/monitor` または `/reviews` を直接開きます（これら 2 つの旧ページは曲ライブラリと履歴のナビゲーションから非表示にしています）。
- `OCRStatic.cmd` で `tests/專案測試圖片/` の静止画を一括認識し、`OCRRegression.cmd` で OCR 回帰テストを実行します。
- 監視はゲームウィンドウの画像だけを取得し、メモリ読み取り、インジェクション、ゲーム操作は行いません。詳細は[Phase 4B 監視の説明](docs/PHASE4B_MONITOR.md)と[Phase 5A 送信設計](docs/PHASE5A_SUBMISSIONS.md)を参照してください。

## データベースとスキャンの境界

データ構造は `Pack -> Song -> GameDifficulty -> PlayRecord` です。Schema 11 では、カタログ譜面が未登録の自作曲に対して `PlayRecord.song_id` で直接紐付ける正式記録にも対応しています。全テーブル、インデックス、トリガー、マイグレーション手順は[docs/DATABASE.md](docs/DATABASE.md)にまとめています。

- 各 `SongFolder` を独立した曲としてルートディレクトリと相対パスで識別します。同名、同じ Artist、同じファイルハッシュであってもフォルダーをまたいで統合しません。
- 旧データベース（Schema 1 から 11）は起動時に 1 バージョンずつバックアップとハッシュ検証を行ってから Schema 12 へ移行し、失敗時は自動ロールバックします。
- ファイルスキャンは `.sm`、`.dwi`、`.osu` だけから曲名と作者を読み取り、曲フォルダー内のサブディレクトリへの再帰やシンボリックリンクの追跡は行いません。1 ファイルの上限は 64 MiB です。
- 完全スキャンで見つからないソースは `is_present = 0` を付けるだけで、曲 ID、難易度、履歴は削除しません。

## テスト

ユニットテストとブラウザー DOM テストを実行します。

```powershell
python -X utf8 -m unittest discover -s tests
```

OCR 用の仮想環境を使う場合は `.venv-ocr\Scripts\python.exe -X utf8 -m unittest discover -s tests` を実行します。OCR 静止画回帰テストは `OCRRegression.cmd` を実行します。

## 関連ドキュメント

- [ユーザーガイド](docs/USER_GUIDE.md)
- [友人向けインストール・使用手順](docs/FRIEND_SETUP.md)
- [ゲームフォルダーモード](docs/GAME_RESULTS.md)
- [SQLite Schema 12 データモデル](docs/DATABASE.md)
- [公式 K モードインポートの説明](docs/OFFICIAL_IMPORT.md)
- [確認済みの要件](docs/REQUIREMENTS.md)
- [検証記録](docs/VALIDATION.md)

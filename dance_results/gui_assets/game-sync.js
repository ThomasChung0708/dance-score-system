'use strict';
// Game folder mode: results.jsonl + song lists straight from the game (no OCR).
(() => {
  const {$, element, api, downloadExport} = DanceCommon;
  const button = $('game-button');
  const dialog = $('game-dialog');
  const bar = $('game-status');
  let lastCatalog;
  let lastDetail = '';
  let lastSkipped = '';

  function time(value) {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleTimeString();
  }

  function summary(status) {
    if (!status.game_dir) return '尚未設定遊戲資料夾：按右上「遊戲資料夾」選有 dance.exe 的資料夾，之後每一首的成績會自動存進來。';
    if (status.state === 'syncing' && !status.last_sync_at) return '正在讀取遊戲的歌單與成績…（第一次要幾秒鐘）';
    if (status.state === 'error') return '遊戲同步失敗：' + (status.last_error || '');
    const parts = ['已連結遊戲：' + status.game_dir];
    parts.push(status.character_label ? '角色 ' + status.character_label : '這個遊戲還沒有角色');
    if (status.last_sync_at) parts.push('最後檢查 ' + time(status.last_sync_at));
    if (status.imported_total) parts.push('這次開啟後新增 ' + status.imported_total + ' 筆成績');
    if (status.pending.length) parts.push(status.pending.length + ' 筆等歌單更新後再存');
    if (status.rejected.length) parts.push(status.rejected.length + ' 筆沒存進來（在「遊戲資料夾」裡看原因）');
    if (status.last_error) parts.push(status.last_error);
    return parts.join(' · ');
  }

  function renderDetail(status) {
    const rows = [];
    const add = (label, value) => rows.push([label, value]);
    if (status.catalog) {
      const c = status.catalog;
      add('歌單', `官方新增 ${c.official_added || 0}、更新 ${c.official_updated || 0}；外部新增 ${c.external_added || 0}、更新 ${c.external_updated || 0}`);
      if (c.cache_roots) add('外部歌資料夾', c.cache_roots.join('；'));
      if (c.cache_missing) add('外部歌', '遊戲還沒有歌曲快取（開一次遊戲進選歌畫面就會產生）');
    }
    status.last_imported.slice(0, 5).forEach((item) => {
      add('新成績', `${item.title || ''} ${item.difficulty} ${item.lamp || ''} EX ${item.ex_score}`);
    });
    // Rebuilding unchanged rows every poll would clear the user's text selection.
    const key = JSON.stringify(rows);
    if (key === lastDetail) return;
    lastDetail = key;
    $('game-detail').replaceChildren(...rows.map(([label, value]) => {
      const row = element('p');
      row.append(element('strong', '', label + '：'), value);
      return row;
    }));
  }

  // One readable line per skipped results.jsonl line: song, chart, judgements and why.
  function skippedMeta(item) {
    const parts = [];
    if (item.at) {
      const date = new Date(item.at);
      parts.push(Number.isNaN(date.getTime()) ? item.at : date.toLocaleString());
    }
    const chart = [item.difficulty, item.level !== undefined ? 'LV' + item.level : ''].filter(Boolean).join(' ');
    if (chart) parts.push(chart);
    if (item.grade) parts.push(item.grade);
    const counts = [item.perfect, item.cool, item.bad, item.miss];
    if (counts.every(Number.isInteger)) {
      const judged = counts.reduce((sum, value) => sum + value, 0);
      parts.push('判定 ' + judged + (item.chart_judged !== undefined ? ' / 整首 ' + item.chart_judged : ''));
    }
    if (item.failed) parts.push('沒過關');
    if (item.online) parts.push('連線');
    if (Number.isInteger(item.offset)) parts.push('第 ' + item.offset + ' 位元組');
    return parts.join(' · ');
  }

  function renderSkipped(status) {
    const section = $('game-skipped');
    if (!section) return;
    const items = [
      ...status.rejected.map((item) => ['沒存', item]),
      ...status.pending.map((item) => ['等歌單更新', item]),
    ];
    const key = JSON.stringify(items);
    if (key === lastSkipped) return;
    lastSkipped = key;
    section.hidden = items.length === 0;
    $('game-skipped-list').replaceChildren(...items.map(([kind, item]) => {
      const row = element('li');
      row.append(
        element('strong', '', item.title || '看不出歌名'),
        element('span', 'game-skipped-meta', skippedMeta(item)),
        element('span', 'game-skipped-reason', kind + '：' + (item.reason || '')),
      );
      return row;
    }));
  }

  function renderCharacters(status) {
    const select = $('game-character');
    if (!select || select.matches(':focus')) return;
    select.replaceChildren();
    if (!status.characters.length) {
      const option = element('option', '', status.game_dir ? '這個遊戲還沒有角色' : '先儲存遊戲資料夾');
      select.append(option);
      select.disabled = true;
      return;
    }
    status.characters.forEach((c) => {
      const option = element('option', '', c.label + (c.has_results ? '' : ' · 還沒有成績紀錄'));
      option.value = c.key;
      option.selected = c.selected;
      select.append(option);
    });
    select.disabled = false;
  }

  function hideManualImports(status) {
    // With a game folder the song folders are followed automatically; a manual SONG rescan
    // would only do the same thing by hand.
    const scan = $('scan-button');
    if (scan) scan.hidden = Boolean(status.game_dir);
  }

  function render(status) {
    hideManualImports(status);
    renderCharacters(status);
    if (bar) {
      bar.textContent = summary(status);
      bar.hidden = false;
      bar.classList.toggle('error', status.state === 'error');
    }
    if (button) button.classList.toggle('linked', Boolean(status.game_dir));
    const retryButton = $('game-retry-rejected');
    if (retryButton) {
      const count = Array.isArray(status.rejected) ? status.rejected.length : 0;
      retryButton.hidden = count === 0;
      if (count > 0 && !retryButton.disabled) {
        retryButton.textContent = '重試未存紀錄（' + count + '）';
      }
    }
    renderDetail(status);
    renderSkipped(status);
    const catalogAt = status.catalog ? status.catalog.synced_at : null;
    if (lastCatalog !== undefined && catalogAt && catalogAt !== lastCatalog) {
      // The song list just changed (e.g. the first sync after choosing the game folder).
      document.dispatchEvent(new CustomEvent('game-catalog-updated', {detail: status}));
    }
    lastCatalog = catalogAt;
  }

  async function refresh() {
    try {
      render(await api('/api/game'));
    } catch (error) {
      if (bar) {
        bar.textContent = error.message;
        bar.hidden = false;
      }
    }
  }

  function showResult(status) {
    const box = $('game-result');
    if (!box) return;
    if (status.state === 'error') {
      box.hidden = true;
      showError(status.last_error || '同步失敗');
      return;
    }
    const run = status.last_run || {};
    const parts = ['已同步 ' + time(status.last_sync_at)];
    parts.push(run.imported ? '新增 ' + run.imported + ' 筆成績' : '沒有新成績');
    if (run.catalog_changed) parts.push('歌單已更新');
    if (run.pending) parts.push(run.pending + ' 筆等歌單更新後再存');
    if (run.rejected) parts.push(run.rejected + ' 筆沒存進來（看下面清單）');
    let text = parts.join(' · ');
    const selected = status.characters.find((c) => c.selected);
    if (selected && !selected.has_results) {
      text += '。這個角色還沒有成績紀錄檔：用會寫成績紀錄的新版遊戲打完一首歌後，就會自動出現。';
    }
    box.textContent = text;
    box.hidden = false;
  }

  async function saveAndSync(body) {
    const save = $('game-save');
    const select = $('game-character');
    showError('');
    $('game-result').hidden = true;
    save.disabled = true;
    select.disabled = true;
    const label = save.textContent;
    save.textContent = '同步中…';
    try {
      const status = await api('/api/game/settings', body);
      render(status);
      showResult(status);
    } catch (error) {
      showError(error.message);
    } finally {
      save.disabled = false;
      save.textContent = label;
      select.disabled = select.options.length === 0 || !select.value;
    }
  }

  async function retryRejected() {
    const retryButton = $('game-retry-rejected');
    if (!retryButton) return;
    const label = retryButton.textContent;
    showError('');
    retryButton.disabled = true;
    retryButton.textContent = '重試中…';
    try {
      const result = await api('/api/game/retry-rejected', {});
      if (result.status) render(result.status);
      const box = $('game-result');
      if (box) {
        box.textContent = (
          '已重試 ' + result.attempted + ' 筆：成功匯入 ' + result.imported
          + ' 筆、待歌單同步 ' + result.unresolved + ' 筆、仍無法匯入 ' + result.still_rejected + ' 筆'
        );
        box.hidden = false;
      }
    } catch (error) {
      showError(error.message);
    } finally {
      retryButton.disabled = false;
      if (!retryButton.hidden && retryButton.textContent === '重試中…') {
        retryButton.textContent = label;
      }
    }
  }

  // Busy label while a click runs; the label comes back even when it fails.
  async function busy(control, label, work) {
    const before = control.textContent;
    showError('');
    control.disabled = true;
    control.textContent = label;
    try {
      await work();
    } catch (error) {
      showError(error.message);
    } finally {
      control.disabled = false;
      control.textContent = before;
    }
  }

  function rescan() {
    return busy($('game-rescan'), '讀取中…', async () => {
      const status = await api('/api/game/rescan', {});
      render(status);
      showResult(status);
    });
  }

  function copyReport() {
    return busy($('game-copy-report'), '準備中…', async () => {
      const {text} = await api('/api/game/report', {});
      const box = $('game-report');
      box.value = text;
      try {
        await navigator.clipboard.writeText(text);
        box.hidden = true;
        $('game-result').textContent = '已複製回報（沒有路徑和名字），可以直接貼給維護者。';
      } catch (error) {
        box.hidden = false;
        box.select();
        $('game-result').textContent = '沒辦法自動複製：請按 Ctrl+C 複製下面的文字。';
      }
      $('game-result').hidden = false;
    });
  }

  function pickFolder() {
    return busy($('game-pick'), '請在跳出的視窗選…', async () => {
      const {game_dir: picked} = await api('/api/game/pick-folder', {});
      if (!picked) return;
      $('game-dir').value = picked;
      await saveAndSync({game_dir: picked});
    });
  }

  async function download(path, filename, trigger) {
    showError('');
    try {
      await downloadExport(path, filename, trigger);
      $('game-result').textContent = '已開始下載 ' + filename;
      $('game-result').hidden = false;
    } catch (error) {
      showError(error.message);
    }
  }

  function showError(message) {
    const box = $('game-error');
    if (!box) return;
    box.textContent = message || '';
    box.hidden = !message;
  }

  if (button && dialog) {
    button.addEventListener('click', async () => {
      showError('');
      try {
        const status = await api('/api/game');
        $('game-dir').value = status.game_dir || '';
        $('game-result').hidden = true;
        render(status);
      } catch (error) {
        showError(error.message);
      }
      dialog.showModal();
    });
    $('game-cancel').addEventListener('click', () => dialog.close());
    // Saving always runs one sync and reports it. No character here: the same folder keeps the
    // current one, another folder starts with its most recently played character.
    $('game-save').addEventListener('click', () => saveAndSync({game_dir: $('game-dir').value}));
    $('game-character').addEventListener('change', (event) => {
      saveAndSync({game_dir: $('game-dir').value, character: event.target.value});
    });
    const retryButton = $('game-retry-rejected');
    if (retryButton) {
      retryButton.addEventListener('click', retryRejected);
    }
    $('game-pick').addEventListener('click', pickFolder);
    $('game-rescan').addEventListener('click', rescan);
    $('game-copy-report').addEventListener('click', copyReport);
    const exportCsv = $('game-export-csv');
    if (exportCsv) {
      exportCsv.addEventListener('click', () => {
        download('/api/export/scores.csv', 'dance-scores.csv', exportCsv);
      });
    }
    const exportJson = $('game-export-json');
    if (exportJson) {
      exportJson.addEventListener('click', () => {
        download('/api/export/scores.json', 'dance-scores.json', exportJson);
      });
    }
    const exportBackup = $('game-export-backup');
    if (exportBackup) {
      exportBackup.addEventListener('click', () => {
        download('/api/export/backup.sqlite3', 'dance-library-backup.sqlite3', exportBackup);
      });
    }
  }

  refresh();
  setInterval(() => {
    if (document.visibilityState !== 'hidden') refresh();
  }, 4000);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'hidden') refresh();
  });
})();

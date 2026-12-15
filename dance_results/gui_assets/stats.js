'use strict';
(() => {
  const $ = (id) => document.getElementById(id);
  const token = document.querySelector('meta[name="dance-token"]').content;
  const LAMPS = ['ACP', 'AC', 'CLEAR', 'FAILED', 'UNPLAYED'];
  const SOURCE_LABELS = {
    official: '官方歌曲 (Official)',
    custom: '自製歌曲 (Custom)',
    unknown: '未分類來源',
  };
  let version = 0;
  let currentStats = null;
  let sourceFilter = 'all';

  function element(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value !== undefined) node.textContent = String(value);
    return node;
  }

  function formatRate(rate) {
    return rate === null || rate === undefined ? '—' : rate.toFixed(1) + '%';
  }

  function step5(numerator, denominator) {
    if (!denominator || !numerator) return 0;
    const raw = Math.round((numerator / denominator) * 20) * 5;
    return Math.min(100, Math.max(5, raw));
  }

  function lampBar(lamps, total) {
    const bar = element('div', 'stats-bar');
    if (!total) return bar;
    let remaining = 100;
    const active = LAMPS.filter((lamp) => (lamps[lamp] || 0) > 0);
    active.forEach((lamp, index) => {
      const count = lamps[lamp] || 0;
      const pct = index === active.length - 1
        ? remaining
        : Math.min(remaining, step5(count, total));
      remaining = Math.max(0, remaining - pct);
      if (pct > 0) {
        const seg = element('span', 'stats-bar-seg stats-seg-' + lamp.toLowerCase() + ' pct-' + pct);
        seg.title = lamp + ': ' + count;
        bar.append(seg);
      }
    });
    return bar;
  }

  function lampPills(lamps) {
    const list = element('div', 'stats-lamp-pills');
    LAMPS.forEach((lamp) => {
      const pill = element('span', 'stats-lamp-pill stats-lamp-' + lamp.toLowerCase());
      pill.append(element('span', '', lamp), element('strong', '', lamps[lamp] || 0));
      list.append(pill);
    });
    return list;
  }

  function renderSummary(stats) {
    const overall = stats.overall;
    const cards = [
      ['總歌曲數', overall.total_songs, '已遊玩 ' + overall.played_songs + ' 首'],
      ['譜面進度', overall.played_charts + ' / ' + overall.total_charts, '已通關 ' + overall.cleared_charts + ' 譜面'],
      ['已遊玩通關率', formatRate(overall.clear_rate), '全譜面通關率 ' + formatRate(overall.total_clear_rate)],
      ['總遊玩次數', overall.total_plays, '近 14 日 ' + stats.recent_14_days_total + ' 次'],
    ];
    const grid = $('stats-summary-grid');
    grid.replaceChildren(...cards.map(([label, value, sub]) => {
      const card = element('div', 'stats-card');
      card.append(
        element('span', 'stats-card-label', label),
        element('strong', 'stats-card-value', value),
        element('span', 'stats-card-sub', sub),
      );
      return card;
    }));
    const overallLamps = $('stats-overall-lamps');
    overallLamps.replaceChildren(
      lampBar(overall.lamps, overall.total_charts),
      lampPills(overall.lamps),
    );
  }

  function renderSources(stats) {
    const container = $('stats-source-grid');
    const entries = Object.values(stats.by_source_type || {});
    container.replaceChildren(...entries.map((item) => {
      const card = element('article', 'stats-source-card');
      card.append(element('h3', '', SOURCE_LABELS[item.source_type] || item.source_type));
      const dl = element('dl', 'stats-source-metrics');
      const rows = [
        ['歌曲數 / 已遊玩', item.songs + ' / ' + item.played_songs],
        ['譜面數 / 已遊玩', item.total_charts + ' / ' + item.played_charts],
        ['通關數 / 通關率', item.cleared_charts + ' · ' + formatRate(item.clear_rate)],
        ['總遊玩次數', item.total_plays],
      ];
      rows.forEach(([label, value]) => {
        const pair = element('div', '');
        pair.append(element('dt', '', label), element('dd', '', value));
        dl.append(pair);
      });
      card.append(dl, lampBar(item.lamps, item.total_charts), lampPills(item.lamps));
      return card;
    }));
  }

  function renderRecentDays(stats) {
    const days = stats.recent_days || [];
    const maxPlays = Math.max(0, ...days.map((day) => day.plays));
    $('stats-recent-note').textContent = '近 14 日合計 ' + stats.recent_14_days_total + ' 次遊玩（UTC 日期）。';
    const chart = $('stats-recent-chart');
    chart.replaceChildren(...days.map((day) => {
      const col = element('div', 'stats-day-col');
      const heightClass = 'bar-h-' + step5(day.plays, maxPlays);
      const track = element('div', 'stats-day-track');
      const fill = element('div', 'stats-day-fill ' + heightClass);
      fill.title = day.date + '：遊玩 ' + day.plays + ' 次，通關 ' + day.cleared + ' 次';
      track.append(fill);
      col.append(
        element('span', 'stats-day-count', day.plays),
        track,
        element('span', 'stats-day-label', day.date.slice(5)),
      );
      return col;
    }));
  }

  function levelView(row) {
    if (sourceFilter === 'all') return row;
    return (row.by_source_type && row.by_source_type[sourceFilter]) || null;
  }

  function renderLevels(stats) {
    const tbody = $('stats-level-rows');
    const rows = [];
    (stats.by_level || []).forEach((item) => {
      const data = levelView(item);
      if (!data || data.total_charts === 0) return;
      const tr = element('tr', 'record-row');
      const label = item.game_level === null || item.game_level === undefined
        ? '未設定'
        : 'LV ' + item.game_level;
      const cells = [
        ['LV', 'stats-num', label],
        ['譜面進度', 'stats-num', data.played_charts + ' / ' + data.total_charts],
        ['通關率', 'stats-num', formatRate(data.clear_rate)],
        ['ACP', 'stats-num', data.lamps.ACP || 0],
        ['AC', 'stats-num', data.lamps.AC || 0],
        ['CLEAR', 'stats-num', data.lamps.CLEAR || 0],
        ['FAILED', 'stats-num', data.lamps.FAILED || 0],
        ['UNPLAYED', 'stats-num', data.lamps.UNPLAYED || 0],
      ];
      cells.forEach(([caption, cls, value]) => {
        const td = element('td', cls, value);
        td.dataset.label = caption;
        tr.append(td);
      });
      const barCell = element('td', '');
      barCell.dataset.label = '燈號比例';
      barCell.append(lampBar(data.lamps, data.total_charts));
      tr.append(barCell);
      rows.push(tr);
    });
    if (!rows.length) {
      const tr = element('tr', 'empty-records');
      const td = element('td', '', '目前沒有符合條件的譜面統計資料。');
      td.colSpan = 9;
      tr.append(td);
      rows.push(tr);
    }
    tbody.replaceChildren(...rows);
  }

  function setError(message) {
    const box = $('stats-message');
    box.textContent = message || '';
    box.hidden = !message;
  }

  async function load() {
    const current = ++version;
    try {
      const response = await fetch('/api/stats', {headers: {'X-Dance-Token': token}});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || '讀取統計失敗');
      if (current !== version) return;
      currentStats = data;
      setError('');
      const stamp = new Date(data.generated_at);
      $('stats-updated').textContent = '更新時間：' + (
        Number.isNaN(stamp.valueOf()) ? data.generated_at : stamp.toLocaleString()
      );
      renderSummary(data);
      renderSources(data);
      renderRecentDays(data);
      renderLevels(data);
    } catch (error) {
      if (current !== version) return;
      setError(error.message);
      $('stats-updated').textContent = '無法載入統計，請重新整理。';
    }
  }

  async function downloadExport(path, filename, button) {
    const status = $('stats-export-status');
    const original = button.textContent;
    button.disabled = true;
    button.textContent = '準備中…';
    setError('');
    try {
      const response = await fetch(path, {headers: {'X-Dance-Token': token}});
      if (!response.ok) {
        let message = '下載失敗';
        try {
          const payload = await response.json();
          if (payload && payload.error) message = payload.error;
        } catch (_error) {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      status.textContent = '已開始下載 ' + filename;
      status.hidden = false;
    } catch (error) {
      setError(error.message);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  document.querySelectorAll('.stats-filter-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      sourceFilter = btn.dataset.sourceFilter || 'all';
      document.querySelectorAll('.stats-filter-btn').forEach((other) => {
        other.classList.toggle('selected', other === btn);
      });
      if (currentStats) renderLevels(currentStats);
    });
  });

  $('stats-refresh').addEventListener('click', load);
  $('stats-export-csv').addEventListener('click', (event) => {
    downloadExport('/api/export/scores.csv', 'dance-scores.csv', event.currentTarget);
  });
  $('stats-export-json').addEventListener('click', (event) => {
    downloadExport('/api/export/scores.json', 'dance-scores.json', event.currentTarget);
  });
  $('stats-export-backup').addEventListener('click', (event) => {
    downloadExport('/api/export/backup.sqlite3', 'dance-library-backup.sqlite3', event.currentTarget);
  });

  window.addEventListener('dance-record-update', load);
  window.addEventListener('storage', (event) => {
    if (event.key === 'dance-record-update') load();
  });
  load();
})();

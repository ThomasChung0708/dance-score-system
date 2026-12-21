'use strict';
(() => {
  const {$, element, api, downloadExport} = DanceCommon;
  const LAMPS = ['ACP', 'AC', 'CLEAR', 'FAILED', 'UNPLAYED'];
  const SOURCE_LABELS = {
    official: '官方歌曲 (Official)',
    custom: '自製歌曲 (Custom)',
    unknown: '未分類來源',
  };
  let version = 0;
  let currentStats = null;
  let sourceFilter = 'all';
  let showAllLevels = false;
  const PLAYED_LAMPS = ['ACP', 'AC', 'CLEAR', 'FAILED'];
  const MATRIX_MAX_LEVEL = 25;

  function formatRate(rate) {
    return rate === null || rate === undefined ? '—' : rate.toFixed(1) + '%';
  }

  // Exact widths through CSSOM (allowed by style-src 'self'); 17 ACP of 12106 charts stays 0.14%.
  function lampBar(lamps, total, keys = LAMPS) {
    const bar = element('div', 'stats-bar');
    if (!total) return bar;
    keys.forEach((lamp) => {
      const count = lamps[lamp] || 0;
      if (!count) return;
      const seg = element('span', 'stats-bar-seg stats-seg-' + lamp.toLowerCase());
      seg.style.width = (count * 100 / total) + '%';
      seg.title = lamp + ': ' + count;
      bar.append(seg);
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
    $('stats-recent-note').textContent = '近 14 日合計 ' + stats.recent_14_days_total + ' 次遊玩。一天從早上 5 點開始算（本機時間）。';
    const chart = $('stats-recent-chart');
    chart.replaceChildren(...days.map((day) => {
      const col = element('div', 'stats-day-col');
      const track = element('div', 'stats-day-track');
      const fill = element('div', 'stats-day-fill');
      fill.style.height = (maxPlays ? day.plays * 100 / maxPlays : 0) + '%';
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

  function renderMatrix(stats) {
    const byLevel = new Map((stats.by_level || []).map((item) => [item.game_level, levelView(item)]));
    const tiles = [];
    for (let level = 1; level <= MATRIX_MAX_LEVEL; level += 1) {
      const data = byLevel.get(level);
      const tile = element('div', 'stats-lv-tile');
      tile.dataset.level = level;
      tile.append(element('span', 'stats-lv-name', 'LV ' + level));
      if (!data || !data.total_charts) {
        tile.classList.add('is-empty');
        tile.append(element('span', 'stats-lv-sub', '沒有譜面'));
      } else {
        tile.append(
          element('strong', 'stats-lv-value', data.cleared_charts + ' / ' + data.played_charts),
          element('span', 'stats-lv-sub', '過關 / 玩過 · 共 ' + data.total_charts + ' 譜'),
          lampBar(data.lamps, data.played_charts, PLAYED_LAMPS),
        );
      }
      tiles.push(tile);
    }
    $('stats-level-matrix').replaceChildren(...tiles);
    const rest = {played: 0, cleared: 0, total: 0};
    byLevel.forEach((data, level) => {
      if (!data || (level !== null && level >= 1 && level <= MATRIX_MAX_LEVEL)) return;
      rest.played += data.played_charts;
      rest.cleared += data.cleared_charts;
      rest.total += data.total_charts;
    });
    $('stats-level-rest').textContent = rest.total
      ? 'LV 26 以上和沒有 LV 的譜面：過關 ' + rest.cleared + ' / 玩過 ' + rest.played + '，共 ' + rest.total + ' 譜。按「全部 LV」看全部。'
      : '';
  }

  function renderLevelView(stats) {
    $('stats-level-matrix-wrap').hidden = showAllLevels;
    $('stats-level-table-wrap').hidden = !showAllLevels;
    $('stats-level-toggle').textContent = showAllLevels ? '只看 LV 1–25' : '全部 LV';
    $('stats-level-toggle').setAttribute('aria-pressed', String(showAllLevels));
    if (showAllLevels) renderLevels(stats);
    else renderMatrix(stats);
  }

  function chartLink(item) {
    const link = element('a', 'stats-song-link', item.title || '歌曲 #' + item.song_id);
    link.href = '/?' + new URLSearchParams({song_id: item.song_id});
    return link;
  }

  function chartMeta(item) {
    return item.difficulty + (item.game_level ? ' LV ' + item.game_level : '');
  }

  function chartList(title, items, describe, emptyText) {
    const card = element('article', 'stats-target-card');
    card.append(element('h3', '', title));
    if (!items.length) {
      card.append(element('p', 'history-note', emptyText));
      return card;
    }
    const list = element('ol', 'stats-chart-list');
    items.forEach((item) => {
      const li = element('li', 'stats-chart-item');
      li.dataset.songId = item.song_id;
      li.append(chartLink(item), element('span', 'stats-chart-meta', chartMeta(item) + ' · ' + describe(item)));
      list.append(li);
    });
    card.append(list);
    return card;
  }

  const describeLamp = (item) => item.from_lamp + ' → ' + item.lamp;
  const describeGain = (item) => 'EX ' + item.from_ex + ' → ' + item.ex_score + '（+' + item.gain + '）';

  function windowCards(summary) {
    return [
      ['玩了幾次', summary.plays, '次'],
      ['新燈號', summary.new_lamp_count, '個譜面'],
      ['分數進步', summary.improvement_count, '個譜面'],
    ].map(([label, value, sub]) => {
      const card = element('div', 'stats-card');
      card.append(
        element('span', 'stats-card-label', label),
        element('strong', 'stats-card-value', value),
        element('span', 'stats-card-sub', sub),
      );
      return card;
    });
  }

  function clockRange(summary) {
    const options = {hour: '2-digit', minute: '2-digit'};
    const start = new Date(summary.start);
    const end = new Date(summary.end);
    return start.toLocaleDateString(undefined, {month: 'numeric', day: 'numeric'}) + ' ' +
      start.toLocaleTimeString(undefined, options) + '–' + end.toLocaleTimeString(undefined, options);
  }

  function renderToday(stats) {
    const today = stats.today;
    $('stats-today-note').textContent = today.plays
      ? '今天玩了 ' + today.plays + ' 次（' + clockRange(today) + '）。'
      : '今天還沒有玩。下面是最近幾次的結果。';
    $('stats-today').replaceChildren(...windowCards(today));
    $('stats-today-lists').replaceChildren(
      chartList('今天的新燈號', today.new_lamps, describeLamp, '今天還沒有新燈號。'),
      chartList('今天分數進步最多', today.improvements, describeGain, '今天還沒有打破自己的 EX 紀錄。'),
    );
    const sessions = stats.sessions || [];
    $('stats-sessions-note').textContent = '休息超過 ' + stats.session_gap_minutes + ' 分鐘，就算新的一次。';
    $('stats-sessions').replaceChildren(...(sessions.length ? sessions.map((session) => {
      const li = element('li', 'stats-session');
      const head = element('div', 'stats-session-head');
      head.append(
        element('strong', '', clockRange(session)),
        element('span', 'stats-chart-meta', '玩 ' + session.plays + ' 次 · 新燈號 ' + session.new_lamp_count +
          ' · 進步 ' + session.improvement_count),
      );
      li.append(head);
      const changes = [
        ...session.new_lamps.slice(0, 3).map((item) => [item, describeLamp(item)]),
        ...session.improvements.slice(0, 3).map((item) => [item, describeGain(item)]),
      ];
      if (changes.length) {
        const list = element('ul', 'stats-chart-list');
        changes.forEach(([item, text]) => {
          const row = element('li', 'stats-chart-item');
          row.append(chartLink(item), element('span', 'stats-chart-meta', chartMeta(item) + ' · ' + text));
          list.append(row);
        });
        li.append(list);
      }
      return li;
    }) : [element('li', 'history-note', '還沒有遊玩紀錄。')]));
    $('stats-card-download').disabled = !sessions.length;
  }

  function renderTargets(stats) {
    const {near_ac: nearAc, near_acp: nearAcp} = stats.targets;
    $('stats-targets').replaceChildren(
      chartList('差一點就 AC（共 ' + nearAc.count + ' 譜）', nearAc.charts,
        (item) => 'BAD+MISS 最少 ' + item.gap + ' 個', '目前沒有。'),
      chartList('差一點就 ACP（共 ' + nearAcp.count + ' 譜）', nearAcp.charts,
        (item) => 'COOL 最少 ' + item.gap + ' 個', '目前沒有。'),
    );
    $('stats-targets-note').textContent = 'CLEAR 的譜面，最好的一次只錯 ' + nearAc.limit +
      ' 個以內（BAD+MISS），再少錯一點就 AC。AC 的譜面，最好的一次只有 ' + nearAcp.limit +
      ' 個以內 COOL，全部 PERFECT 就 ACP。';
  }

  // Drawn locally and saved as a file; nothing is uploaded.
  function drawCard(stats) {
    const summary = stats.today.plays ? stats.today : stats.sessions[0];
    const canvas = document.createElement('canvas');
    canvas.width = 720;
    canvas.height = 400;
    const ctx = canvas.getContext('2d');
    const font = (size, weight = 400) => weight + ' ' + size + 'px "Microsoft JhengHei", "Noto Sans TC", sans-serif';
    ctx.fillStyle = '#111413';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#f3d586';
    ctx.font = font(30, 700);
    ctx.fillText(stats.today.plays ? '今天的成績' : '最近一次的成績', 32, 56);
    ctx.fillStyle = '#9aa19b';
    ctx.font = font(18);
    ctx.fillText(clockRange(summary), 32, 88);
    [['玩了', summary.plays], ['新燈號', summary.new_lamp_count], ['進步', summary.improvement_count]]
      .forEach(([label, value], index) => {
        const x = 32 + index * 220;
        ctx.fillStyle = '#9aa19b';
        ctx.font = font(18);
        ctx.fillText(label, x, 136);
        ctx.fillStyle = '#e8ece8';
        ctx.font = font(48, 700);
        ctx.fillText(String(value), x, 190);
      });
    const lines = [
      ...summary.new_lamps.map((item) => item.title + '  ' + chartMeta(item) + '  ' + describeLamp(item)),
      ...summary.improvements.map((item) => item.title + '  ' + chartMeta(item) + '  +' + item.gain + ' EX'),
    ].slice(0, 5);
    ctx.font = font(18);
    ctx.fillStyle = '#e8ece8';
    lines.forEach((line, index) => ctx.fillText(line, 32, 238 + index * 30, canvas.width - 64));
    ctx.fillStyle = '#5e635d';
    ctx.font = font(14);
    ctx.fillText('熱舞 Online · 個人統計', 32, canvas.height - 20);
    return canvas;
  }

  function downloadCard() {
    if (!currentStats || !(currentStats.sessions || []).length) return;
    drawCard(currentStats).toBlob((blob) => {
      if (!blob) {
        setError('小卡做不出來，請再試一次。');
        return;
      }
      const url = URL.createObjectURL(blob);
      const link = element('a');
      link.href = url;
      link.download = 'dance-today.png';
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, 'image/png');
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
      const data = await api('/api/stats');
      if (current !== version) return;
      currentStats = data;
      setError('');
      const stamp = new Date(data.generated_at);
      $('stats-updated').textContent = '更新時間：' + (
        Number.isNaN(stamp.valueOf()) ? data.generated_at : stamp.toLocaleString()
      );
      renderToday(data);
      renderTargets(data);
      renderSummary(data);
      renderSources(data);
      renderRecentDays(data);
      renderLevelView(data);
    } catch (error) {
      if (current !== version) return;
      setError(error.message);
      $('stats-updated').textContent = '無法載入統計，請重新整理。';
    }
  }

  async function download(path, filename, button) {
    setError('');
    try {
      await downloadExport(path, filename, button);
      $('stats-export-status').textContent = '已開始下載 ' + filename;
      $('stats-export-status').hidden = false;
    } catch (error) {
      setError(error.message);
    }
  }

  document.querySelectorAll('.stats-filter-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      sourceFilter = btn.dataset.sourceFilter || 'all';
      document.querySelectorAll('.stats-filter-btn').forEach((other) => {
        other.classList.toggle('selected', other === btn);
        other.setAttribute('aria-pressed', String(other === btn));
      });
      if (currentStats) renderLevelView(currentStats);
    });
  });
  $('stats-level-toggle').addEventListener('click', () => {
    showAllLevels = !showAllLevels;
    if (currentStats) renderLevelView(currentStats);
  });
  $('stats-card-download').addEventListener('click', downloadCard);

  $('stats-refresh').addEventListener('click', load);
  $('stats-export-csv').addEventListener('click', (event) => {
    download('/api/export/scores.csv', 'dance-scores.csv', event.currentTarget);
  });
  $('stats-export-json').addEventListener('click', (event) => {
    download('/api/export/scores.json', 'dance-scores.json', event.currentTarget);
  });
  $('stats-export-backup').addEventListener('click', (event) => {
    download('/api/export/backup.sqlite3', 'dance-library-backup.sqlite3', event.currentTarget);
  });

  window.addEventListener('dance-record-update', load);
  window.addEventListener('storage', (event) => {
    if (event.key === 'dance-record-update') load();
  });
  load();
})();

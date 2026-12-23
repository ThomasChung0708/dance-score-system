'use strict';
// Serverless client-side rival score comparison. Friend files stay in browser memory.
((root) => {
  const MAX_FILE_BYTES = 25 * 1024 * 1024;
  const MAX_RECORDS = 100000;
  const SQLITE_MAGIC = 'SQLite format 3';
  const LAMP_RANK = {UNPLAYED: 0, FAILED: 1, CLEAR: 2, AC: 3, ACP: 4};
  const COMPLETED_LAMPS = new Set(['CLEAR', 'AC', 'ACP']);
  const VALID_DIFFICULTIES = new Set(['EASY', 'NORMAL', 'HARD']);
  const DIFFICULTY_ORDER = {EASY: 0, NORMAL: 1, HARD: 2};
  const UNMATCHED_LABELS = {
    missing: '你電腦裡沒有這首歌',
    notes_mismatch: '譜面音符數不同',
    ambiguous: '同名歌曲超過一首無法確定',
  };
  const SQLITE_HINT = '這是資料庫備份檔（.sqlite3），請朋友按「匯出成績 JSON」傳 dance-scores.json 給你喔！';
  const CSV_HINT = '這是 Excel 表格檔（.csv），請選 dance-scores.json 喔！';
  const BAD_JSON_HINT = '這個檔案不是正確的成績 JSON（缺少 records 紀錄清單），請確認選的是「匯出成績 JSON」下載的 dance-scores.json。';

  function cleanString(value) {
    return typeof value === 'string' ? value.trim() : '';
  }

  function positiveInt(value) {
    return Number.isSafeInteger(value) && value > 0 ? value : null;
  }

  function nonNegInt(value) {
    return Number.isSafeInteger(value) && value >= 0 ? value : null;
  }

  function normText(value) {
    if (typeof value !== 'string') return '';
    return value.normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
  }

  function normId(value) {
    if (typeof value !== 'string') return '';
    return value.trim().toLowerCase();
  }

  function normFolder(value) {
    if (typeof value !== 'string') return '';
    return value
      .replace(/\\/g, '/')
      .replace(/^\/+|\/+$/g, '')
      .replace(/\/+/g, '/')
      .trim()
      .toLowerCase();
  }

  function detectFriendName(records) {
    const counts = new Map();
    for (const rec of records) {
      if (!rec || typeof rec !== 'object' || Array.isArray(rec)) continue;
      const name = cleanString(rec.player_name);
      if (!name) continue;
      counts.set(name, (counts.get(name) || 0) + 1);
    }
    let bestName = '';
    let bestCount = 0;
    for (const [name, count] of counts.entries()) {
      if (count > bestCount) {
        bestName = name;
        bestCount = count;
      }
    }
    return bestName || '朋友';
  }

  function friendGroupKey(rec, sourceType, difficulty) {
    const officialGn = sourceType === 'official' ? normId(rec.official_gn) : '';
    if (officialGn) return 'gn:' + officialGn + '|' + difficulty;
    const sid = positiveInt(rec.song_id);
    if (sid !== null) return 'sid:' + sid + '|' + difficulty;
    const extId = sourceType !== 'official' ? normId(rec.external_pack_id) : '';
    const folder = normFolder(rec.relative_folder);
    if (extId) return 'ext:' + extId + '|' + folder + '|' + difficulty;
    if (folder) {
      return 'fld:' + sourceType + '|' + normText(rec.pack_name) + '|' + folder + '|' + difficulty;
    }
    return 'ttl:' + sourceType + '|' + normText(rec.title) + '|' + normText(rec.artist) + '|' + difficulty;
  }

  function parseFriendPayload(payload) {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      throw new Error(BAD_JSON_HINT);
    }
    if (!Array.isArray(payload.records)) {
      throw new Error(BAD_JSON_HINT);
    }
    if (payload.records.length > MAX_RECORDS) {
      throw new Error('這個檔案裡有超過 100,000 筆紀錄，超過處理上限，無法載入。');
    }

    const friendName = detectFriendName(payload.records);
    const groups = new Map();

    for (const rec of payload.records) {
      if (!rec || typeof rec !== 'object' || Array.isArray(rec)) continue;
      const difficulty = cleanString(rec.difficulty).toUpperCase();
      if (!VALID_DIFFICULTIES.has(difficulty)) continue;

      const rawSource = cleanString(rec.source_type).toLowerCase();
      const sourceType = rawSource === 'official' ? 'official' : (rawSource || 'custom');
      const key = friendGroupKey(rec, sourceType, difficulty);
      let group = groups.get(key);
      if (!group) {
        group = {
          key,
          title: '',
          artist: '',
          source_type: sourceType,
          official_gn: '',
          external_pack_id: '',
          pack_name: '',
          relative_folder: '',
          difficulty,
          game_level: null,
          best_lamp: 'UNPLAYED',
          best_ex_score: null,
          completedNotes: new Set(),
          anyNotes: new Set(),
          play_count: 0,
        };
        groups.set(key, group);
      }

      const title = cleanString(rec.title);
      if (!group.title && title) group.title = title;
      const artist = cleanString(rec.artist);
      if (!group.artist && artist) group.artist = artist;
      if (sourceType === 'official') {
        const gn = cleanString(rec.official_gn);
        if (!group.official_gn && gn) group.official_gn = gn;
      } else {
        const extId = cleanString(rec.external_pack_id);
        if (!group.external_pack_id && extId) group.external_pack_id = extId;
      }
      const packName = cleanString(rec.pack_name);
      if (!group.pack_name && packName) group.pack_name = packName;
      const relFolder = cleanString(rec.relative_folder);
      if (!group.relative_folder && relFolder) group.relative_folder = relFolder;
      const level = positiveInt(rec.game_level);
      if (group.game_level === null && level !== null) group.game_level = level;

      const lamp = cleanString(rec.lamp_status).toUpperCase();
      const completion = cleanString(rec.completion_status).toUpperCase();
      const notes = positiveInt(rec.total_notes);
      const p = nonNegInt(rec.perfect);
      const c = nonNegInt(rec.cool);
      const b = nonNegInt(rec.bad);
      const m = nonNegInt(rec.miss);
      const hasAllJudgments = p !== null && c !== null && b !== null && m !== null;
      const judgedTotal = hasAllJudgments ? p + c + b + m : null;

      if (LAMP_RANK[lamp] && LAMP_RANK[lamp] > LAMP_RANK[group.best_lamp]) {
        group.best_lamp = lamp;
      }

      if (completion === 'COMPLETED') {
        const observed = notes !== null ? notes : (judgedTotal !== null && judgedTotal > 0 ? judgedTotal : null);
        if (observed !== null) {
          group.completedNotes.add(observed);
          group.anyNotes.add(observed);
        }
      } else if (notes !== null) {
        group.anyNotes.add(notes);
      }

      if (completion === 'COMPLETED' && COMPLETED_LAMPS.has(lamp)) {
        const ex = nonNegInt(rec.ex_score);
        let arithmeticOk = ex !== null;
        if (arithmeticOk && hasAllJudgments) {
          if (ex !== 2 * p + c) arithmeticOk = false;
          if (notes !== null && judgedTotal !== notes) arithmeticOk = false;
        }
        if (arithmeticOk && (group.best_ex_score === null || ex > group.best_ex_score)) {
          group.best_ex_score = ex;
        }
      }

      group.play_count += 1;
    }

    const charts = [];
    for (const group of groups.values()) {
      if (group.best_lamp === 'UNPLAYED' && group.best_ex_score === null) continue;
      const completedArr = [...group.completedNotes].sort((a, b) => a - b);
      const anyArr = [...group.anyNotes].sort((a, b) => a - b);
      const observedNotes = completedArr.length ? completedArr : anyArr;
      const paused = group.completedNotes.size > 1;
      const totalNotes = paused ? null : (observedNotes.length === 1 ? observedNotes[0] : null);
      charts.push({
        title: group.title || '未知歌曲',
        artist: group.artist,
        source_type: group.source_type,
        official_gn: group.official_gn,
        external_pack_id: group.external_pack_id,
        pack_name: group.pack_name,
        relative_folder: group.relative_folder,
        difficulty: group.difficulty,
        game_level: group.game_level,
        best_lamp: group.best_lamp,
        best_ex_score: paused ? null : group.best_ex_score,
        total_notes: totalNotes,
        observed_notes: observedNotes,
        comparison_paused: paused,
        play_count: group.play_count,
      });
    }

    return {
      friendName,
      totalRecords: payload.records.length,
      charts,
    };
  }

  function addToIndex(map, key, value) {
    let list = map.get(key);
    if (!list) {
      list = [];
      map.set(key, list);
    }
    list.push(value);
  }

  function notesMatchStrict(local, friend) {
    const localNotes = positiveInt(local.total_notes);
    if (localNotes === null) return false;
    if (friend.comparison_paused) {
      return Array.isArray(friend.observed_notes) && friend.observed_notes.includes(localNotes);
    }
    const friendNotes = positiveInt(friend.total_notes);
    return friendNotes !== null && localNotes === friendNotes;
  }

  function compareWithCatalog(catalogCharts, friendData) {
    const byOfficialGn = new Map();
    const byOfficialTitle = new Map();
    const byExternalPackId = new Map();
    const byPackFolder = new Map();
    const byCustomTitleArtist = new Map();
    const byCustomTitle = new Map();

    for (const chart of catalogCharts || []) {
      const diff = cleanString(chart.difficulty).toUpperCase();
      if (!VALID_DIFFICULTIES.has(diff)) continue;
      if (chart.source_type === 'official') {
        const gn = normId(chart.official_gn);
        if (gn) addToIndex(byOfficialGn, gn + '|' + diff, chart);
        const title = normText(chart.title);
        if (title) addToIndex(byOfficialTitle, title + '|' + diff, chart);
      } else {
        const extId = normId(chart.external_pack_id);
        if (extId) addToIndex(byExternalPackId, extId + '|' + diff, chart);
        const folder = normFolder(chart.relative_folder);
        if (folder) {
          addToIndex(byPackFolder, normText(chart.pack_name) + '|' + folder + '|' + diff, chart);
        }
        const title = normText(chart.title);
        if (title) {
          addToIndex(byCustomTitle, title + '|' + diff, chart);
          const artist = normText(chart.artist);
          if (artist) {
            addToIndex(byCustomTitleArtist, title + '|' + artist + '|' + diff, chart);
          }
        }
      }
    }

    const provisional = [];
    const unmatched = [];

    for (const friend of friendData.charts || []) {
      const diff = friend.difficulty;
      let match = null;
      let reason = 'missing';

      if (friend.source_type === 'official') {
        const gn = normId(friend.official_gn);
        if (gn) {
          const candidates = byOfficialGn.get(gn + '|' + diff) || [];
          if (candidates.length === 1) {
            const local = candidates[0];
            const localNotes = positiveInt(local.total_notes);
            const friendNotes = positiveInt(friend.total_notes);
            if (!friend.comparison_paused && !local.comparison_paused
                && localNotes !== null && friendNotes !== null && localNotes !== friendNotes) {
              reason = 'notes_mismatch';
            } else {
              match = {local, tier: 1};
            }
          } else if (candidates.length > 1) {
            const exact = candidates.filter((c) => notesMatchStrict(c, friend));
            if (exact.length === 1) match = {local: exact[0], tier: 1};
            else reason = 'ambiguous';
          } else {
            reason = 'missing';
          }
        } else {
          const title = normText(friend.title);
          const candidates = title ? (byOfficialTitle.get(title + '|' + diff) || []) : [];
          if (!candidates.length) {
            reason = 'missing';
          } else if (positiveInt(friend.total_notes) !== null) {
            const exact = candidates.filter((c) => notesMatchStrict(c, friend));
            if (exact.length === 1) {
              match = {local: exact[0], tier: 3};
            } else if (exact.length > 1) {
              reason = 'ambiguous';
            } else if (candidates.length === 1 && positiveInt(candidates[0].total_notes) === null) {
              match = {local: candidates[0], tier: 3};
            } else if (candidates.some((c) => positiveInt(c.total_notes) !== null)) {
              reason = 'notes_mismatch';
            } else {
              reason = 'ambiguous';
            }
          } else if (candidates.length === 1) {
            const local = candidates[0];
            if (friend.comparison_paused && notesMatchStrict(local, friend)) {
              match = {local, tier: 3};
            } else if (!friend.comparison_paused && positiveInt(local.total_notes) === null) {
              match = {local, tier: 3};
            } else {
              reason = 'notes_mismatch';
            }
          } else {
            reason = 'ambiguous';
          }
        }
      } else {
        let sawNotesMismatch = false;
        let sawAmbiguous = false;

        // Tier 2a: external_pack_id + total_notes
        const extId = normId(friend.external_pack_id);
        if (extId) {
          let candidates = byExternalPackId.get(extId + '|' + diff) || [];
          const friendFolder = normFolder(friend.relative_folder);
          if (candidates.length > 1 && friendFolder) {
            const sameFolder = candidates.filter((c) => normFolder(c.relative_folder) === friendFolder);
            if (sameFolder.length) candidates = sameFolder;
          }
          if (candidates.length) {
            const exact = candidates.filter((c) => notesMatchStrict(c, friend));
            if (exact.length === 1) match = {local: exact[0], tier: 2};
            else if (exact.length > 1) sawAmbiguous = true;
            else sawNotesMismatch = true;
          }
        }

        // Tier 2b: (pack_name, relative_folder, difficulty) + total_notes
        const friendFolder = normFolder(friend.relative_folder);
        if (!match && !sawAmbiguous && !sawNotesMismatch && friendFolder) {
          const candidates = byPackFolder.get(
            normText(friend.pack_name) + '|' + friendFolder + '|' + diff,
          ) || [];
          if (candidates.length) {
            const exact = candidates.filter((c) => notesMatchStrict(c, friend));
            if (exact.length === 1) match = {local: exact[0], tier: 2};
            else if (exact.length > 1) sawAmbiguous = true;
            else sawNotesMismatch = true;
          }
        }

        // Tier 3: moved-folder / legacy fallback strictly requiring matching total_notes > 0
        if (!match && !sawAmbiguous && !sawNotesMismatch) {
          const title = normText(friend.title);
          const artist = normText(friend.artist);
          if (title) {
            const candidates = artist
              ? (byCustomTitleArtist.get(title + '|' + artist + '|' + diff) || [])
              : (byCustomTitle.get(title + '|' + diff) || []);
            if (candidates.length) {
              if (positiveInt(friend.total_notes) !== null) {
                const exact = candidates.filter((c) => notesMatchStrict(c, friend));
                if (exact.length === 1) match = {local: exact[0], tier: 3};
                else if (exact.length > 1) sawAmbiguous = true;
                else sawNotesMismatch = true;
              } else {
                sawNotesMismatch = true;
              }
            }
          }
        }

        if (!match) {
          reason = sawAmbiguous ? 'ambiguous' : (sawNotesMismatch ? 'notes_mismatch' : 'missing');
        }
      }

      if (match) {
        provisional.push({friend, local: match.local, tier: match.tier});
      } else {
        unmatched.push({
          friend,
          reason,
          reasonLabel: UNMATCHED_LABELS[reason] || UNMATCHED_LABELS.missing,
        });
      }
    }

    // Enforce 1-to-1 uniqueness: if two friend charts claim the same local chart,
    // higher tier wins; same-tier collision marks both ambiguous.
    const claims = new Map();
    for (const item of provisional) {
      const localKey = item.local.song_id + '|' + item.local.difficulty;
      addToIndex(claims, localKey, item);
    }

    const matched = [];
    for (const claimants of claims.values()) {
      if (claimants.length === 1) {
        matched.push(buildComparisonRow(claimants[0]));
        continue;
      }
      const bestTier = Math.min(...claimants.map((item) => item.tier));
      const winners = claimants.filter((item) => item.tier === bestTier);
      if (winners.length === 1) {
        matched.push(buildComparisonRow(winners[0]));
        for (const loser of claimants) {
          if (loser !== winners[0]) {
            unmatched.push({
              friend: loser.friend,
              reason: 'ambiguous',
              reasonLabel: UNMATCHED_LABELS.ambiguous,
            });
          }
        }
      } else {
        for (const item of claimants) {
          unmatched.push({
            friend: item.friend,
            reason: 'ambiguous',
            reasonLabel: UNMATCHED_LABELS.ambiguous,
          });
        }
      }
    }

    const summary = {
      commonCount: 0,
      unplayedLocalCount: 0,
      exComparableCount: 0,
      exWin: 0,
      exTie: 0,
      exLose: 0,
      lampWin: 0,
      lampTie: 0,
      lampLose: 0,
      unmatchedTotal: unmatched.length,
      unmatchedByReason: {missing: 0, notes_mismatch: 0, ambiguous: 0},
      tierCounts: {1: 0, 2: 0, 3: 0},
    };

    for (const row of matched) {
      summary.tierCounts[row.tier] = (summary.tierCounts[row.tier] || 0) + 1;
      if (row.unplayedLocal) {
        summary.unplayedLocalCount += 1;
        continue;
      }
      summary.commonCount += 1;
      if (row.lampOutcome === 'win') summary.lampWin += 1;
      else if (row.lampOutcome === 'lose') summary.lampLose += 1;
      else summary.lampTie += 1;

      if (row.comparableEx) {
        summary.exComparableCount += 1;
        if (row.exOutcome === 'win') summary.exWin += 1;
        else if (row.exOutcome === 'lose') summary.exLose += 1;
        else summary.exTie += 1;
      }
    }

    for (const item of unmatched) {
      if (Object.prototype.hasOwnProperty.call(summary.unmatchedByReason, item.reason)) {
        summary.unmatchedByReason[item.reason] += 1;
      }
    }

    return {
      friendName: friendData.friendName,
      totalFriendCharts: (friendData.charts || []).length,
      matched,
      unmatched,
      summary,
    };
  }

  function buildComparisonRow({friend, local, tier}) {
    const myLamp = LAMP_RANK[local.best_lamp] !== undefined ? local.best_lamp : 'UNPLAYED';
    const friendLamp = LAMP_RANK[friend.best_lamp] !== undefined ? friend.best_lamp : 'UNPLAYED';
    const unplayedLocal = myLamp === 'UNPLAYED';
    const bothPlayed = !unplayedLocal;

    let lampOutcome = 'na';
    if (bothPlayed) {
      const myRank = LAMP_RANK[myLamp];
      const friendRank = LAMP_RANK[friendLamp];
      lampOutcome = myRank > friendRank ? 'win' : (myRank < friendRank ? 'lose' : 'tie');
    }

    const localNotes = positiveInt(local.total_notes);
    const friendNotes = positiveInt(friend.total_notes);
    const myEx = nonNegInt(local.best_ex_score);
    const friendEx = nonNegInt(friend.best_ex_score);
    const comparableEx = Boolean(
      bothPlayed
      && !local.comparison_paused
      && !friend.comparison_paused
      && myEx !== null
      && friendEx !== null
      && localNotes !== null
      && friendNotes !== null
      && localNotes === friendNotes
    );

    const exDiff = comparableEx ? myEx - friendEx : null;
    const exOutcome = !comparableEx ? 'na' : (exDiff > 0 ? 'win' : (exDiff < 0 ? 'lose' : 'tie'));
    const gameLevel = positiveInt(local.game_level) ?? positiveInt(friend.game_level);

    return {
      song_id: local.song_id,
      title: local.title || friend.title,
      artist: local.artist || friend.artist,
      source_type: local.source_type,
      pack_name: local.pack_name || '',
      difficulty: local.difficulty,
      game_level: gameLevel,
      total_notes: localNotes ?? friendNotes,
      tier,
      bothPlayed,
      unplayedLocal,
      myLamp,
      friendLamp,
      myEx: local.comparison_paused ? null : myEx,
      friendEx: friend.comparison_paused ? null : friendEx,
      myPaused: Boolean(local.comparison_paused),
      friendPaused: Boolean(friend.comparison_paused),
      comparableEx,
      exDiff,
      exOutcome,
      lampOutcome,
    };
  }

  function filterRows(matched, outcomeFilter, lvFilter) {
    const filtered = matched.filter((row) => {
      if (outcomeFilter === 'unplayed') {
        if (!row.unplayedLocal) return false;
      } else {
        if (!row.bothPlayed) return false;
        if (outcomeFilter === 'ex_behind' && row.exOutcome !== 'lose') return false;
        if (outcomeFilter === 'lamp_behind' && row.lampOutcome !== 'lose') return false;
        if (outcomeFilter === 'leading') {
          const isLeading = row.exOutcome === 'win'
            || (row.exOutcome !== 'lose' && row.lampOutcome === 'win');
          if (!isLeading) return false;
        }
      }

      if (lvFilter === '1-25') {
        if (row.game_level === null || row.game_level < 1 || row.game_level > 25) return false;
      } else if (lvFilter === 'none') {
        if (row.game_level !== null) return false;
      } else if (lvFilter !== 'all') {
        const target = Number(lvFilter);
        if (!Number.isSafeInteger(target) || row.game_level !== target) return false;
      }
      return true;
    });

    filtered.sort((a, b) => {
      if (outcomeFilter === 'ex_behind') {
        const diffA = a.exDiff === null ? 0 : Math.abs(a.exDiff);
        const diffB = b.exDiff === null ? 0 : Math.abs(b.exDiff);
        if (diffA !== diffB) return diffA - diffB;
      }
      const lvA = a.game_level === null ? -1 : a.game_level;
      const lvB = b.game_level === null ? -1 : b.game_level;
      if (lvA !== lvB) return lvB - lvA;
      const titleCmp = (a.title || '').localeCompare(b.title || '');
      if (titleCmp !== 0) return titleCmp;
      return (DIFFICULTY_ORDER[a.difficulty] ?? 9) - (DIFFICULTY_ORDER[b.difficulty] ?? 9);
    });
    return filtered;
  }

  async function readAndParseFriendFile(file) {
    if (!file) throw new Error('請選擇朋友的 dance-scores.json 檔案。');
    const lowerName = (file.name || '').toLowerCase();
    if (lowerName.endsWith('.sqlite3') || lowerName.endsWith('.sqlite') || lowerName.endsWith('.db')) {
      throw new Error(SQLITE_HINT);
    }
    if (lowerName.endsWith('.csv')) {
      throw new Error(CSV_HINT);
    }

    if (typeof file.slice === 'function') {
      const headBytes = new Uint8Array(await file.slice(0, 16).arrayBuffer());
      let magic = '';
      for (let i = 0; i < headBytes.length; i += 1) {
        magic += String.fromCharCode(headBytes[i]);
      }
      if (magic.startsWith(SQLITE_MAGIC)) {
        throw new Error(SQLITE_HINT);
      }
    }

    if (file.size > MAX_FILE_BYTES) {
      throw new Error('檔案超過 25 MB 上限，請確認選的是「匯出成績 JSON」下載的 dance-scores.json。');
    }

    const rawText = (await file.text()).replace(/^\uFEFF/, '');
    if (rawText.startsWith('record_id,played_at')) {
      throw new Error(CSV_HINT);
    }

    let parsed;
    try {
      parsed = JSON.parse(rawText);
    } catch (_error) {
      throw new Error(BAD_JSON_HINT);
    }
    return parseFriendPayload(parsed);
  }

  const exported = {
    MAX_FILE_BYTES,
    MAX_RECORDS,
    UNMATCHED_LABELS,
    normText,
    normId,
    normFolder,
    parseFriendPayload,
    compareWithCatalog,
    filterRows,
    readAndParseFriendFile,
  };

  if (typeof module === 'object' && module.exports) {
    module.exports = exported;
  }
  if (root) {
    root.DanceRival = exported;
  }

  // Browser UI controller for /stats
  if (typeof document === 'undefined' || !root || !root.DanceCommon) return;

  const {$, element, api} = root.DanceCommon;
  if (!$('rival-section')) return;

  let loadedFriendData = null;
  let loadedFileName = '';
  let currentComparison = null;
  let outcomeFilter = 'all';
  let lvFilter = 'all';
  let loadGeneration = 0;

  function setError(message) {
    const box = $('rival-error');
    box.textContent = message || '';
    box.hidden = !message;
  }

  function setStatus(message) {
    const box = $('rival-status');
    box.textContent = message || '';
    box.hidden = !message;
  }

  function formatDiff(row) {
    if (!row.comparableEx) return '—';
    if (row.exDiff > 0) return '+' + row.exDiff;
    return String(row.exDiff);
  }

  function diffClass(row) {
    if (!row.comparableEx) return 'rival-diff rival-diff-na';
    if (row.exDiff > 0) return 'rival-diff rival-diff-win';
    if (row.exDiff < 0) return 'rival-diff rival-diff-lose';
    return 'rival-diff rival-diff-tie';
  }

  function formatEx(value, paused) {
    if (paused) return '比對暫停';
    return value === null || value === undefined ? '—' : String(value);
  }

  function updateLvOptions(matched) {
    const select = $('rival-lv-filter');
    const levels = new Set();
    let hasUnset = false;
    for (const row of matched) {
      if (row.game_level === null) hasUnset = true;
      else levels.add(row.game_level);
    }
    const previous = lvFilter;
    const options = [
      ['all', '全部 LV'],
      ['1-25', 'LV 1–25'],
      ...[...levels].sort((a, b) => a - b).map((lv) => [String(lv), 'LV ' + lv]),
    ];
    if (hasUnset) options.push(['none', 'LV 未設定']);

    select.replaceChildren(...options.map(([value, label]) => {
      const opt = element('option', '', label);
      opt.value = value;
      return opt;
    }));
    if (options.some(([value]) => value === previous)) {
      select.value = previous;
    } else {
      lvFilter = 'all';
      select.value = 'all';
    }
  }

  function updateFilterPillCounts(matched) {
    const counts = {
      all: 0,
      ex_behind: 0,
      lamp_behind: 0,
      leading: 0,
      unplayed: 0,
    };
    for (const row of matched) {
      if (row.unplayedLocal) {
        counts.unplayed += 1;
        continue;
      }
      counts.all += 1;
      if (row.exOutcome === 'lose') counts.ex_behind += 1;
      if (row.lampOutcome === 'lose') counts.lamp_behind += 1;
      if (row.exOutcome === 'win' || (row.exOutcome !== 'lose' && row.lampOutcome === 'win')) {
        counts.leading += 1;
      }
    }
    const labels = {
      all: '全部共同譜面',
      ex_behind: '我分數落後',
      lamp_behind: '我燈號落後',
      leading: '我領先',
      unplayed: '朋友玩過但我還沒玩',
    };
    document.querySelectorAll('.rival-filter-btn').forEach((btn) => {
      const key = btn.dataset.rivalFilter;
      btn.textContent = labels[key] + ' (' + (counts[key] || 0) + ')';
      const active = key === outcomeFilter;
      btn.classList.toggle('selected', active);
      btn.setAttribute('aria-pressed', String(active));
    });
  }

  function renderSummaryCards(result) {
    const s = result.summary;
    const cards = [
      [
        '共同玩過',
        String(s.commonCount),
        s.unplayedLocalCount
          ? '張譜面 · 另有 ' + s.unplayedLocalCount + ' 張你還沒玩'
          : '張譜面',
      ],
      [
        '分數 勝 / 平 / 敗',
        s.exWin + ' / ' + s.exTie + ' / ' + s.exLose,
        '雙方皆有完奏 EX 且音符數一致（共 ' + s.exComparableCount + ' 張）',
      ],
      [
        '燈號 領先 / 平手 / 落後',
        s.lampWin + ' / ' + s.lampTie + ' / ' + s.lampLose,
        'ACP > AC > CLEAR > FAILED',
      ],
    ];
    $('rival-summary-grid').replaceChildren(...cards.map(([label, value, sub]) => {
      const card = element('div', 'stats-card');
      card.append(
        element('span', 'stats-card-label', label),
        element('strong', 'stats-card-value', value),
        element('span', 'stats-card-sub', sub),
      );
      return card;
    }));
  }

  function renderTable(result) {
    const tbody = $('rival-rows');
    const rows = filterRows(result.matched, outcomeFilter, lvFilter);
    if (!rows.length) {
      const tr = element('tr', 'empty-records');
      const td = element('td', '', '這個篩選條件下沒有譜面。');
      td.colSpan = 7;
      tr.append(td);
      tbody.replaceChildren(tr);
      return;
    }

    tbody.replaceChildren(...rows.map((row) => {
      const tr = element('tr', 'record-row rival-row');
      tr.dataset.songId = String(row.song_id);
      tr.dataset.difficulty = row.difficulty;

      const songTd = element('td', 'rival-song-cell');
      songTd.dataset.label = '歌曲';
      const link = element('a', 'stats-song-link', row.title);
      link.href = '/?' + new URLSearchParams({song_id: row.song_id});
      const subText = row.source_type === 'official'
        ? '官方歌曲'
        : (row.pack_name || '自製歌曲');
      songTd.append(link, element('span', 'rival-song-sub', subText));

      const diffTd = element(
        'td',
        'stats-num',
        row.difficulty + (row.game_level !== null ? ' LV ' + row.game_level : ''),
      );
      diffTd.dataset.label = '難度 / LV';

      const myLampTd = element('td', 'rival-lamp-cell');
      myLampTd.dataset.label = '我的燈號';
      myLampTd.append(root.DanceFX.lamp(row.myLamp, {compact: true}));

      const friendLampTd = element('td', 'rival-lamp-cell');
      friendLampTd.dataset.label = '朋友燈號';
      friendLampTd.append(root.DanceFX.lamp(row.friendLamp, {compact: true}));

      const myExTd = element('td', 'stats-num', formatEx(row.myEx, row.myPaused));
      myExTd.dataset.label = '我的 EX';

      const friendExTd = element('td', 'stats-num', formatEx(row.friendEx, row.friendPaused));
      friendExTd.dataset.label = '朋友 EX';

      const diffExTd = element('td', 'stats-num ' + diffClass(row), formatDiff(row));
      diffExTd.dataset.label = '分數差';

      tr.append(songTd, diffTd, myLampTd, friendLampTd, myExTd, friendExTd, diffExTd);
      return tr;
    }));
  }

  function renderUnmatched(result) {
    const container = $('rival-unmatched');
    const s = result.summary;
    if (!s.unmatchedTotal) {
      container.replaceChildren(
        element('p', 'history-note', '朋友檔案裡全部 ' + result.totalFriendCharts + ' 張譜面都成功配對到你的歌曲庫！'),
      );
      return;
    }

    const parts = [];
    for (const reason of ['missing', 'notes_mismatch', 'ambiguous']) {
      const count = s.unmatchedByReason[reason] || 0;
      if (count > 0) parts.push(UNMATCHED_LABELS[reason] + ' ' + count + ' 張');
    }

    const details = element('details', 'rival-unmatched-box');
    const summaryEl = element(
      'summary',
      'rival-unmatched-summary',
      '無法配對的譜面：共 ' + s.unmatchedTotal + ' 張（' + parts.join('、') + '）',
    );
    const list = element('ul', 'rival-unmatched-list');
    for (const item of result.unmatched) {
      const li = element('li', 'rival-unmatched-item');
      li.dataset.reason = item.reason;
      const meta = [
        item.friend.difficulty + (item.friend.game_level !== null ? ' LV ' + item.friend.game_level : ''),
        item.friend.best_lamp,
        item.friend.best_ex_score !== null ? 'EX ' + item.friend.best_ex_score : null,
      ].filter(Boolean).join(' · ');
      li.append(
        element('span', 'rival-unmatched-title', item.friend.title),
        element('span', 'stats-chart-meta', meta),
        element('span', 'rival-reason-tag rival-reason-' + item.reason, item.reasonLabel),
      );
      list.append(li);
    }
    details.append(summaryEl, list);
    container.replaceChildren(details);
  }

  function renderComparison(result) {
    currentComparison = result;
    $('rival-empty').hidden = true;
    $('rival-results').hidden = false;
    $('rival-clear-btn').hidden = false;
    $('rival-banner').textContent = '正在和「' + result.friendName + '」比對成績（來源檔案：' + loadedFileName + '，僅在本機瀏覽器計算，不會上傳）';
    renderSummaryCards(result);
    updateLvOptions(result.matched);
    updateFilterPillCounts(result.matched);
    renderTable(result);
    renderUnmatched(result);
  }

  function clearComparison() {
    loadGeneration += 1;
    loadedFriendData = null;
    loadedFileName = '';
    currentComparison = null;
    outcomeFilter = 'all';
    lvFilter = 'all';
    $('rival-file-input').value = '';
    setError('');
    setStatus('');
    $('rival-results').hidden = true;
    $('rival-clear-btn').hidden = true;
    $('rival-empty').hidden = false;
    $('rival-summary-grid').replaceChildren();
    $('rival-rows').replaceChildren();
    $('rival-unmatched').replaceChildren();
  }

  async function refreshWithLocalCatalog() {
    if (!loadedFriendData) return;
    const gen = ++loadGeneration;
    setStatus('正在讀取你的歌曲庫並比對成績…');
    try {
      const catalog = await api('/api/rival/catalog');
      if (gen !== loadGeneration) return;
      const result = compareWithCatalog(catalog.charts || [], loadedFriendData);
      setStatus('');
      setError('');
      renderComparison(result);
    } catch (error) {
      if (gen !== loadGeneration) return;
      setStatus('');
      setError(error.message || '無法讀取本機歌曲庫，請重新整理後再試。');
    }
  }

  async function handleFileSelected(file) {
    if (!file) return;
    setError('');
    setStatus('正在檢查檔案格式…');
    const gen = ++loadGeneration;
    try {
      const friendData = await readAndParseFriendFile(file);
      if (gen !== loadGeneration) return;
      if (!friendData.charts.length) {
        setStatus('');
        setError('這個檔案裡沒有可以比對的成績紀錄。');
        return;
      }
      loadedFriendData = friendData;
      loadedFileName = file.name || 'dance-scores.json';
      outcomeFilter = 'all';
      lvFilter = 'all';
      await refreshWithLocalCatalog();
    } catch (error) {
      if (gen !== loadGeneration) return;
      setStatus('');
      setError(error.message || '無法讀取這個檔案，請確認是正確的 dance-scores.json。');
    }
  }

  $('rival-file-btn').addEventListener('click', () => {
    $('rival-file-input').click();
  });

  $('rival-file-input').addEventListener('change', (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) handleFileSelected(file);
  });

  $('rival-clear-btn').addEventListener('click', clearComparison);

  document.querySelectorAll('.rival-filter-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      outcomeFilter = btn.dataset.rivalFilter || 'all';
      if (currentComparison) {
        updateFilterPillCounts(currentComparison.matched);
        renderTable(currentComparison);
      }
    });
  });

  $('rival-lv-filter').addEventListener('change', (event) => {
    lvFilter = event.target.value || 'all';
    if (currentComparison) renderTable(currentComparison);
  });

  window.addEventListener('dance-record-update', () => {
    if (loadedFriendData) refreshWithLocalCatalog();
  });
  window.addEventListener('storage', (event) => {
    if (event.key === 'dance-record-update' && loadedFriendData) {
      refreshWithLocalCatalog();
    }
  });
})(typeof window !== 'undefined' ? window : globalThis);

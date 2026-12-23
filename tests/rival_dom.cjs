const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.argv[2]);
const [base, outDir] = process.argv.slice(3);

function writeFile(name, content) {
  const filePath = path.join(outDir, name);
  fs.writeFileSync(filePath, content);
  return filePath;
}

async function main() {
  const sqliteByExt = writeFile('dance-library-backup.sqlite3', Buffer.from('SQLite format 3\0dummy'));
  const sqliteDisguised = writeFile('disguised.json', Buffer.from('SQLite format 3\0dummy'));
  const csvFile = writeFile('dance-scores.csv', '\uFEFFrecord_id,played_at,title\r\n1,2026-11-17,Test\r\n');
  const malformedFile = writeFile('broken.json', '{not valid json');

  const newFormatFriend = {
    exported_at: '2026-11-18T00:00:00Z',
    record_count: 8,
    records: [
      // Official HARD: friend CLEAR EX 1490 (local is AC EX 1482 -> I lead lamp, lose EX -8)
      {
        record_id: 1, song_id: 901, title: 'Silly-Go-Round', artist: 'Yuuka',
        source_type: 'official', official_gn: 'sdom5023k.gn', external_pack_id: '',
        pack_name: '', relative_folder: 'K/15023/sdom5023k.gn',
        difficulty: 'HARD', game_level: 18, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'CLEAR',
        ex_score: 1490, perfect: 744, cool: 2, bad: 1, miss: 0, total_notes: 747,
      },
      // Official NORMAL: friend ACP EX 872 (local is CLEAR EX 830 -> I lose lamp, lose EX -42)
      {
        record_id: 2, song_id: 901, title: 'Silly-Go-Round', artist: 'Yuuka',
        source_type: 'official', official_gn: 'sdom5023k.gn', external_pack_id: '',
        pack_name: '', relative_folder: 'K/15023/sdom5023k.gn',
        difficulty: 'NORMAL', game_level: 9, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'ACP',
        ex_score: 872, perfect: 436, cool: 0, bad: 0, miss: 0, total_notes: 436,
      },
      // Official EASY: friend AC EX 720 (local is UNPLAYED -> 朋友玩過但我還沒玩)
      {
        record_id: 3, song_id: 901, title: 'Silly-Go-Round', artist: 'Yuuka',
        source_type: 'official', official_gn: 'sdom5023k.gn', external_pack_id: '',
        pack_name: '', relative_folder: 'K/15023/sdom5023k.gn',
        difficulty: 'EASY', game_level: 7, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'AC',
        ex_score: 720, perfect: 357, cool: 6, bad: 0, miss: 0, total_notes: 363,
      },
      // Custom HARD (moved folder, matched via external_pack_id): friend CLEAR EX 1180 (local CLEAR EX 1210 -> tie lamp, win EX +30)
      {
        record_id: 4, song_id: 902, title: '外部曲', artist: '作者',
        source_type: 'custom', official_gn: '', external_pack_id: 'sha256:abc',
        pack_name: 'OtherPack', relative_folder: 'OtherPack/MovedSong',
        difficulty: 'HARD', game_level: 12, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'CLEAR',
        ex_score: 1180, perfect: 580, cool: 20, bad: 20, miss: 20, total_notes: 640,
      },
      // Custom HARD FAILED play with higher ex_score MUST NOT inflate friend best_ex_score!
      {
        record_id: 5, song_id: 902, title: '外部曲', artist: '作者',
        source_type: 'custom', official_gn: '', external_pack_id: 'sha256:abc',
        pack_name: 'OtherPack', relative_folder: 'OtherPack/MovedSong',
        difficulty: 'HARD', game_level: 12, player_name: '舊名字',
        completion_status: 'FAILED', lamp_status: 'FAILED',
        ex_score: 1275, perfect: 635, cool: 5, bad: 0, miss: 0, total_notes: 640,
      },
      // Unmatched: missing song
      {
        record_id: 6, song_id: 903, title: '不存在的歌', artist: 'Nobody',
        source_type: 'custom', official_gn: '', external_pack_id: 'sha256:missing',
        pack_name: 'Unknown', relative_folder: 'Unknown/Missing',
        difficulty: 'HARD', game_level: 15, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'CLEAR',
        ex_score: 1000, total_notes: 550,
      },
      // Unmatched: notes_mismatch on Custom EASY (local has 200 notes, friend has 999)
      {
        record_id: 7, song_id: 902, title: '外部曲', artist: '作者',
        source_type: 'custom', official_gn: '', external_pack_id: 'sha256:abc',
        pack_name: 'OtherPack', relative_folder: 'OtherPack/MovedSong',
        difficulty: 'EASY', game_level: 3, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'CLEAR',
        ex_score: 1800, total_notes: 999,
      },
      // Unmatched: ambiguous duplicate custom song (two local songs share 同名曲 + 同作者 + HARD + 500 notes)
      {
        record_id: 8, song_id: 904, title: '同名曲', artist: '同作者',
        source_type: 'custom', official_gn: '', external_pack_id: '',
        pack_name: 'MovedPack', relative_folder: 'MovedPack/Dup',
        difficulty: 'HARD', game_level: 14, player_name: '小美',
        completion_status: 'COMPLETED', lamp_status: 'CLEAR',
        ex_score: 920, total_notes: 500,
      },
    ],
  };

  const legacyFormatFriend = {
    exported_at: '2026-11-18T00:00:00Z',
    record_count: 2,
    records: [
      {
        record_id: 11, song_id: 500, title: 'Silly-Go-Round', artist: 'Yuuka',
        source_type: 'official', pack_name: '', relative_folder: 'K/15023/sdom5023k.gn',
        difficulty: 'HARD', game_level: 18, player_name: '舊版朋友',
        completion_status: 'COMPLETED', lamp_status: 'AC',
        ex_score: 1482, total_notes: 747,
      },
      {
        record_id: 12, song_id: 501, title: '外部曲', artist: '作者',
        source_type: 'custom', pack_name: 'Pack', relative_folder: 'Pack\\Song',
        difficulty: 'HARD', game_level: 12, player_name: '舊版朋友',
        completion_status: 'COMPLETED', lamp_status: 'CLEAR',
        ex_score: 1200, total_notes: 640,
      },
    ],
  };

  const newJsonPath = writeFile('friend-new.json', JSON.stringify(newFormatFriend, null, 2));
  const legacyJsonPath = writeFile('friend-legacy.json', JSON.stringify(legacyFormatFriend, null, 2));

  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => {
      if (/Content Security Policy/.test(message.text())) errors.push(message.text());
    });
    const requests = [];
    page.on('request', (request) => requests.push(new URL(request.url()).host));

    await page.goto(base + '/stats');
    await page.waitForSelector('#rival-section');
    assert.equal(await page.locator('#rival-empty').isVisible(), true);
    assert.equal(await page.locator('#rival-results').isHidden(), true);

    // 1. Trust-boundary rejections: .sqlite3, disguised SQLite magic bytes, .csv, malformed JSON, >25MB.
    await page.setInputFiles('#rival-file-input', sqliteByExt);
    await page.waitForSelector('#rival-error:not([hidden])');
    assert.match(await page.locator('#rival-error').textContent(), /資料庫備份檔（\.sqlite3）/);

    await page.setInputFiles('#rival-file-input', sqliteDisguised);
    await page.waitForSelector('#rival-error:not([hidden])');
    assert.match(await page.locator('#rival-error').textContent(), /資料庫備份檔（\.sqlite3）/);

    await page.setInputFiles('#rival-file-input', csvFile);
    await page.waitForSelector('#rival-error:not([hidden])');
    assert.match(await page.locator('#rival-error').textContent(), /Excel 表格檔（\.csv）/);

    await page.setInputFiles('#rival-file-input', malformedFile);
    await page.waitForSelector('#rival-error:not([hidden])');
    assert.match(await page.locator('#rival-error').textContent(), /不是正確的成績 JSON/);

    // Oversized > 25 MB synthetic File object via DataTransfer (no 25MB temp file needed on disk).
    await page.evaluate(() => {
      const chunk = new Uint8Array(1024 * 1024);
      const parts = Array.from({length: 26}, () => chunk);
      const huge = new File(parts, 'huge.json', {type: 'application/json'});
      const dt = new DataTransfer();
      dt.items.add(huge);
      const input = document.getElementById('rival-file-input');
      input.files = dt.files;
      input.dispatchEvent(new Event('change', {bubbles: true}));
    });
    await page.waitForSelector('#rival-error:not([hidden])');
    assert.match(await page.locator('#rival-error').textContent(), /25 MB/);

    // 2. Load NEW format dance-scores.json.
    await page.setInputFiles('#rival-file-input', newJsonPath);
    await page.waitForSelector('#rival-results:not([hidden])');
    assert.equal(await page.locator('#rival-error').isHidden(), true);
    assert.match(await page.locator('#rival-banner').textContent(), /小美/);

    // Verify summary cards: 3 common, EX 1/0/2, Lamp 1/1/1.
    const cardValues = await page.locator('#rival-summary-grid .stats-card-value').allTextContents();
    assert.deepEqual(cardValues, ['3', '1 / 0 / 2', '1 / 1 / 1']);
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 3);

    // Verify EX diff values (+30 on 外部曲, -8 on Silly-Go-Round HARD, -42 on NORMAL).
    const allRowTexts = await page.locator('#rival-rows .rival-row').allTextContents();
    assert.ok(allRowTexts.some((t) => t.includes('外部曲') && t.includes('+30') && t.includes('1180')), allRowTexts.join('\n'));
    assert.ok(allRowTexts.some((t) => t.includes('Silly-Go-Round') && t.includes('HARD LV 18') && t.includes('-8')), allRowTexts.join('\n'));
    assert.ok(allRowTexts.some((t) => t.includes('Silly-Go-Round') && t.includes('NORMAL LV 9') && t.includes('-42')), allRowTexts.join('\n'));

    // 3. Test outcome filter pills and aria-pressed.
    await page.locator('.rival-filter-btn[data-rival-filter="ex_behind"]').click();
    assert.equal(await page.locator('.rival-filter-btn[data-rival-filter="ex_behind"]').getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('.rival-filter-btn[data-rival-filter="all"]').getAttribute('aria-pressed'), 'false');
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 2);

    await page.locator('.rival-filter-btn[data-rival-filter="lamp_behind"]').click();
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 1);
    assert.match(await page.locator('#rival-rows').textContent(), /NORMAL LV 9/);

    await page.locator('.rival-filter-btn[data-rival-filter="leading"]').click();
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 1);
    assert.match(await page.locator('#rival-rows').textContent(), /外部曲/);

    await page.locator('.rival-filter-btn[data-rival-filter="unplayed"]').click();
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 1);
    assert.match(await page.locator('#rival-rows').textContent(), /EASY LV 7/);

    // 4. Test LV filter back on "all".
    await page.locator('.rival-filter-btn[data-rival-filter="all"]').click();
    await page.selectOption('#rival-lv-filter', '18');
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 1);
    assert.match(await page.locator('#rival-rows').textContent(), /HARD LV 18/);
    await page.selectOption('#rival-lv-filter', 'all');
    assert.equal(await page.locator('#rival-rows .rival-row').count(), 3);

    // 5. Verify unmatched breakdown & expandable list.
    const unmatchedSummary = await page.locator('.rival-unmatched-summary').textContent();
    assert.match(unmatchedSummary, /共 3 張/);
    assert.match(unmatchedSummary, /你電腦裡沒有這首歌 1 張/);
    assert.match(unmatchedSummary, /譜面音符數不同 1 張/);
    assert.match(unmatchedSummary, /同名歌曲超過一首無法確定 1 張/);
    await page.locator('.rival-unmatched-summary').click();
    assert.equal(await page.locator('.rival-unmatched-item').count(), 3);

    // 6. Responsive check at 390px and 320px while comparison table & unmatched list are open.
    for (const width of [390, 320]) {
      await page.setViewportSize({width, height: 844});
      assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
        true,
        'horizontal overflow at ' + width,
      );
    }
    await page.setViewportSize({width: 1440, height: 1000});

    // 7. Deep-link click to /?song_id=<local_song_id>.
    const firstRow = page.locator('#rival-rows .rival-row').first();
    const targetSongId = await firstRow.getAttribute('data-song-id');
    await firstRow.locator('a.stats-song-link').click();
    await page.waitForURL((url) => url.pathname === '/' && url.searchParams.get('song_id') === targetSongId);
    await page.waitForSelector('.song-row.selected');
    assert.equal(await page.locator('.song-row.selected').getAttribute('data-song-id'), targetSongId);

    // 8. Return to /stats, load LEGACY v1.3.1 export (no official_gn / external_pack_id), then clear.
    await page.goto(base + '/stats');
    await page.waitForSelector('#rival-section');
    await page.setInputFiles('#rival-file-input', legacyJsonPath);
    await page.waitForSelector('#rival-results:not([hidden])');
    assert.match(await page.locator('#rival-banner').textContent(), /舊版朋友/);
    assert.deepEqual(await page.locator('#rival-summary-grid .stats-card-value').allTextContents(), ['2', '1 / 1 / 0', '0 / 2 / 0']);

    await page.locator('#rival-clear-btn').click();
    assert.equal(await page.locator('#rival-results').isHidden(), true);
    assert.equal(await page.locator('#rival-empty').isVisible(), true);

    // 9. Zero CSP errors, zero page errors, zero off-loopback requests.
    assert.deepEqual([...new Set(requests)], [new URL(base).host]);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});

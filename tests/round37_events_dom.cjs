const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const base = process.argv[3], songId = process.argv[4];

async function emptyLibraryDoesNotRetry(browser) {
  const context = await browser.newContext();
  const page = await context.newPage();
  await page.route('**/api/bootstrap', route => route.fulfill({
    json: {database: 'empty.sqlite3', roots: []},
  }));
  await page.addInitScript(() => {
    window.progressRetries = 0;
    const timeout = window.setTimeout;
    window.setTimeout = (callback, delay, ...args) => {
      if (String(callback).includes('refreshProgress')) ++window.progressRetries;
      return timeout(callback, delay, ...args);
    };
  });
  await page.goto(base);
  await page.waitForFunction(() => document.querySelector('#totals').textContent === '歌曲庫是空的');
  await page.evaluate(() => {
    window.dispatchEvent(new Event('focus'));
    window.dispatchEvent(new CustomEvent('dance-record-update', {detail: {record_id: 999}}));
  });
  await page.waitForTimeout(1600);
  assert.equal(await page.evaluate(() => window.progressRetries), 0);
  await context.close();
}

// Lets in-flight requests finish; with a paused fake clock no new timer fires meanwhile.
const settle = page => page.waitForTimeout(500);

async function historyPageChecks(browser) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const images = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/api/history/image') images.push(request.url());
  });
  await page.goto(base + '/history?song_id=' + songId);
  await page.locator('.record-row').first().waitFor();
  await page.locator('.motion-control').waitFor();
  assert.equal(await page.locator('nav .motion-control').count(), 0);
  const colors = await page.evaluate(() => Object.fromEntries(['easy', 'normal', 'hard'].map(level => {
    const chip = DanceCommon.element('span', 'difficulty-chip difficulty-' + level);
    document.querySelector('.record-song').append(chip);
    return [level, getComputedStyle(chip).color];
  })));
  assert.notEqual(colors.easy, colors.hard);
  assert.notEqual(colors.normal, colors.hard);
  assert.notEqual(colors.easy, colors.normal);
  // Game-synced plays have no screenshot, so opening one must not ask for it.
  await page.locator('.record-actions button').first().click();
  await page.waitForFunction(() => document.querySelector('#history-metadata').textContent.includes('game-log:'));
  await settle(page);
  assert.deepEqual(images, []);
  assert.equal(await page.locator('#history-image').isHidden(), true);
  assert.equal(await page.locator('#history-image-error').textContent(), '');
  assert.equal(await page.locator('#history-detail summary').last().textContent(), '成績驗證與原始紀錄證據');
  await context.close();
}

async function hiddenTabsPausePollingAndKeepDetailSelection(browser) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const requests = {storage: 0, game: 0};
  let added = 1;
  await page.route('**/api/game', async route => {
    const response = await route.fetch();
    await route.fulfill({json: {
      ...await response.json(),
      catalog: {synced_at: '2026-11-20T00:00:00Z', official_added: added},
    }});
  });
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === '/api/reviews/storage') ++requests.storage;
    if (path === '/api/game') ++requests.game;
  });
  await page.addInitScript(() => {
    let state = 'visible';
    Object.defineProperty(document, 'visibilityState', {get: () => state, configurable: true});
    window.setVisibility = value => {
      state = value;
      document.dispatchEvent(new Event('visibilitychange'));
    };
  });
  await page.clock.install({time: new Date('2026-11-20T00:00:00Z')});
  await page.goto(base + '/');
  await page.clock.pauseAt(new Date('2026-11-20T00:00:10Z'));
  await page.locator('#game-button').click();
  await page.locator('#game-dialog').waitFor();
  await page.waitForFunction(() => document.querySelector('#game-detail').textContent.includes('官方新增 1'));
  await settle(page);
  // Select the status text, then let several unchanged status polls run.
  const selected = await page.evaluate(() => {
    const row = document.querySelector('#game-detail p');
    window.selectedDetail = row;
    getSelection().selectAllChildren(row);
    return getSelection().toString();
  });
  assert.match(selected, /官方新增 1/);
  const before = {...requests};
  await page.clock.runFor(8000);
  await settle(page);
  assert.ok(requests.game > before.game);
  assert.equal(await page.evaluate(() => document.querySelector('#game-detail p') === window.selectedDetail), true);
  assert.equal(await page.evaluate(() => getSelection().toString()), selected);
  added = 2;
  await page.clock.runFor(4000);
  await page.waitForFunction(() => document.querySelector('#game-detail').textContent.includes('官方新增 2'));
  // A hidden tab sends neither status poll, and polls both at once when shown again.
  await page.evaluate(() => window.setVisibility('hidden'));
  await settle(page);
  const hidden = {...requests};
  await page.clock.runFor(30000);
  await settle(page);
  assert.deepEqual(requests, hidden);
  await page.evaluate(() => window.setVisibility('visible'));
  await settle(page);
  assert.deepEqual(requests, {storage: hidden.storage + 1, game: hidden.game + 1});
  await page.clock.runFor(4000);
  await settle(page);
  assert.ok(requests.storage > hidden.storage + 1);
  assert.ok(requests.game > hidden.game + 1);
  await context.close();
}

async function polledNotificationsAreQueued(browser, reducedMotion) {
  const context = await browser.newContext({reducedMotion});
  const page = await context.newPage();
  let events = [];
  await page.route('**/api/reviews/storage', route => route.fulfill({json: {events}}));
  await page.addInitScript(() => {
    window.storagePolls = 0;
    window.addEventListener('dance-storage-status', () => ++window.storagePolls);
  });
  await page.clock.install({time: new Date('2026-11-20T00:00:00Z')});
  await page.goto(base + '/history');
  await page.waitForFunction(() => window.storagePolls > 0);
  await page.clock.pauseAt(new Date('2026-11-20T00:01:00Z'));
  await page.waitForFunction(() => window.storagePolls >= 2);
  events = [99001, 99002].map(record_id => ({
    record_id, catalog_path: 'queue.sqlite3', title: 'Queued result', difficulty: 'HARD',
    ex_score: 100, lamp_status: 'CLEAR', update_summary: {kind: 'NO_UPDATE', label: 'SAVED'},
  }));
  await page.clock.runFor(2000);
  const card = page.locator('.achievement-toast');
  const area = page.locator('#achievement-notifications');
  await card.waitFor();
  assert.equal(await card.getAttribute('data-record-id'), '99001');
  assert.equal(await area.getAttribute('data-delivery-count'), '1');
  assert.equal(JSON.parse(await area.getAttribute('data-last-event')).motion,
    reducedMotion === 'reduce' ? 'reduce' : 'standard');
  assert.deepEqual(await page.evaluate(records => [
    DanceFX.notify(records[1]),
    DanceFX.notify({...records[1], record_id: 99003}, {idempotent: true}),
  ], events), [false, false]);
  await page.clock.runFor(2799);
  assert.equal(await card.getAttribute('data-record-id'), '99001');
  assert.equal(await card.evaluate(node => node.classList.contains('toast-leave')), false);
  await page.clock.runFor(1);
  assert.equal(await card.evaluate(node => node.classList.contains('toast-leave')), true);
  await page.clock.runFor(219);
  assert.equal(await card.getAttribute('data-record-id'), '99001');
  await page.clock.runFor(1);
  assert.equal(await card.getAttribute('data-record-id'), '99002');
  assert.equal(await area.getAttribute('data-delivery-count'), '2');
  await page.clock.runFor(3020);
  assert.equal(await card.count(), 0);
  assert.equal(await area.getAttribute('data-delivery-count'), '2');
  await context.close();
}

async function failedNotificationsDoNotBlockQueue(browser) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/api/reviews/storage', route => route.fulfill({json: {events: []}}));
  await page.clock.install();
  await page.goto(base + '/history');
  await page.evaluate(() => {
    const record = {
      catalog_path: 'failed-queue.sqlite3', title: 'Queued result', difficulty: 'HARD',
      ex_score: 100, lamp_status: 'CLEAR', update_summary: {kind: 'NO_UPDATE', label: 'SAVED'},
    };
    const failed = {
      ...record, update_summary: {kind: 'SCORE_UPDATE', score: {}, label: 'SCORE'},
      achievement_feedback: {tone: {}},
    };
    // Fail at an empty queue, then skip consecutive failures between valid cards.
    DanceFX.notify({...failed, record_id: 99100});
    DanceFX.notify({...record, record_id: 99101});
    DanceFX.notify({...failed, record_id: 99102});
    DanceFX.notify({...failed, record_id: 99103});
    DanceFX.notify({...record, record_id: 99104});
  });
  const card = page.locator('.achievement-toast');
  const area = page.locator('#achievement-notifications');
  assert.equal(await card.getAttribute('data-record-id'), '99101');
  await page.clock.runFor(3020);
  assert.equal(await card.getAttribute('data-record-id'), '99104');
  assert.equal(await area.getAttribute('data-delivery-count'), '2');
  await page.clock.runFor(3020);
  assert.equal(await card.count(), 0);
  assert.deepEqual(errors, []);
  await context.close();
}

async function unavailableLibrarySlowsPolling(browser, status) {
  const context = await browser.newContext();
  const page = await context.newPage();
  let polls = 0, unavailable = false;
  const record = {
    record_id: 99200, catalog_path: 'unavailable.sqlite3', title: 'Recovered result',
    difficulty: 'HARD', ex_score: 100, lamp_status: 'CLEAR',
    update_summary: {kind: 'NO_UPDATE', label: 'SAVED'},
  };
  await page.route('**/api/reviews/storage', route => {
    ++polls;
    return route.fulfill({
      status: unavailable ? status : 200,
      json: {library_ready: !unavailable, events: polls === 1 ? [] : [record]},
    });
  });
  await page.clock.install({time: new Date('2026-11-20T00:00:00Z')});
  await page.clock.pauseAt(new Date('2026-11-20T00:00:01Z'));
  await page.addInitScript(() => {
    window.storageDelays = [];
    window.storageStatuses = 0;
    window.recordUpdates = [];
    window.addEventListener('dance-storage-status', () => ++window.storageStatuses);
    window.addEventListener('dance-record-update', event => window.recordUpdates.push(event.detail));
    const timeout = window.setTimeout;
    window.setTimeout = (callback, delay, ...args) => {
      if (callback.name === 'poll') window.storageDelays.push(delay);
      return timeout(callback, delay, ...args);
    };
  });
  await page.goto(base + '/history');
  await page.waitForFunction(() => window.storageDelays.length === 1);
  assert.deepEqual(await page.evaluate(() => window.storageDelays), [2000]);
  unavailable = true;
  await page.clock.runFor(2000);
  await page.waitForFunction(() => window.storageDelays.length === 2);
  assert.deepEqual(await page.evaluate(() => window.storageDelays), [2000, 10000]);
  assert.equal(await page.evaluate(() => window.storageStatuses), status === 409 ? 1 : 2);
  assert.deepEqual(await page.evaluate(() => window.recordUpdates), []);
  assert.equal(await page.locator('.achievement-toast').count(), 0);
  await page.clock.runFor(9999);
  assert.equal(polls, 2);
  unavailable = false;
  await page.clock.runFor(1);
  await page.waitForFunction(() => window.storageDelays.length === 3);
  assert.deepEqual(await page.evaluate(() => window.storageDelays), [2000, 10000, 2000]);
  assert.equal(await page.evaluate(() => window.recordUpdates.length), 1);
  assert.equal(await page.locator('.achievement-toast').getAttribute('data-record-id'), '99200');
  await page.clock.runFor(2000);
  await page.waitForFunction(() => window.storageDelays.length === 4);
  assert.equal(polls, 4);
  assert.equal(await page.evaluate(() => window.recordUpdates.length), 1);
  await context.close();
}

async function main() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    await unavailableLibrarySlowsPolling(browser, 200);
    await unavailableLibrarySlowsPolling(browser, 409);
    const context = await browser.newContext();
    // Keep the catalog fixed so only imported plays refresh the pages.
    await context.route('**/api/game', async route => {
      const response = await route.fetch();
      await route.fulfill({json: {...await response.json(), catalog: null}});
    });
    const library = await context.newPage();
    const history = await context.newPage();
    const errors = [], dialogs = [];
    for (const page of [library, history]) {
      page.on('pageerror', error => errors.push(error.message));
      page.on('dialog', dialog => { dialogs.push(dialog.message()); dialog.dismiss(); });
      await page.addInitScript(() => {
        window.storagePolls = 0;
        window.recordUpdates = [];
        window.recordStorageEvents = 0;
        window.addEventListener('dance-storage-status', () => ++window.storagePolls);
        window.addEventListener('dance-record-update', event => window.recordUpdates.push(event.detail));
        window.addEventListener('storage', event => {
          if (event.key === 'dance-record-update') ++window.recordStorageEvents;
        });
      });
    }
    await library.goto(base + '/?song_id=' + songId);
    await library.locator('.difficulty-card[data-label="HARD"]').waitFor();
    await library.locator('button.nav-item[title="自製歌曲"]').click();
    await library.locator('#sort').selectOption('desc');
    await library.locator('#search').fill('外部曲');
    await library.waitForFunction(() => document.querySelector('#result-count').textContent === '共 1 首歌曲');
    // Pick the song after selecting a category, which deliberately closes details.
    await library.locator('.song-row[data-song-id="' + songId + '"]').click();
    await library.locator('.difficulty-card[data-label="HARD"]').waitFor();
    await library.locator('.best-difficulty-select').selectOption('EASY');
    await library.locator('.progress-history select[aria-label="成長履歷排序"]').selectOption('asc');
    await library.locator('.growth-pager button').last().click();
    await library.waitForFunction(() => document.querySelector('.growth-count').textContent === '第 21–40 / 61 次遊玩');
    await history.goto(base + '/history?song_id=' + songId + '&difficulty=HARD');
    await history.locator('#history-player').fill('Eithwa');
    await history.getByRole('button', {name: '查詢成績'}).click();
    await history.waitForFunction(() => document.querySelector('#history-count').textContent === '共 61 筆成績 · 本頁 60 筆');
    await history.locator('#history-next').click();
    await history.waitForFunction(() => document.querySelectorAll('.record-row').length === 1);
    await Promise.all([library, history].map(page => page.waitForFunction(() => window.storagePolls > 0)));
    assert.equal(await history.locator('.achievement-toast').count(), 0);
    const refreshes = {library: 0, history: 0};
    library.on('request', request => {
      if (new URL(request.url()).pathname === '/api/packs') ++refreshes.library;
    });
    history.on('request', request => {
      if (new URL(request.url()).pathname === '/api/history') ++refreshes.history;
    });

    let releaseDetail, detailSeen;
    const release = new Promise(resolve => { releaseDetail = resolve; });
    const seen = new Promise(resolve => { detailSeen = resolve; });
    let held = false;
    await library.route('**/api/songs/' + songId, async route => {
      if (held) return route.continue();
      held = true;
      const response = await route.fetch();
      detailSeen();
      await release;
      await route.fulfill({response});
    });
    const sync = () => history.evaluate(async () => {
      const response = await fetch('/api/game/sync', {
        method: 'POST',
        headers: {
          'X-Dance-Token': document.querySelector('meta[name="dance-token"]').content,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({}),
      });
      if (!response.ok) throw new Error(await response.text());
    });
    await sync();
    await seen;
    // Start typing while the refresh response is still in flight.
    const notes = library.locator('.difficulty-card[data-label="HARD"] input[name="notes"]');
    await notes.fill('777');
    releaseDetail();
    await library.waitForFunction(() => document.querySelector('.song-result-panel').textContent.includes('EX 1260'));
    await history.waitForFunction(() => document.querySelector('#history-count').textContent === '共 62 筆成績 · 本頁 2 筆');
    await library.waitForFunction(() => document.querySelector('.detail-play-count').textContent.includes('總遊玩 62 次'));
    assert.match(await library.locator('.song-row.selected .song-play-count').textContent(), /遊玩 62 次/);
    assert.match(await history.locator('#history-play-count').textContent(), /共遊玩 62 次/);
    assert.equal(await notes.inputValue(), '777');
    assert.equal(await library.locator('.difficulty-card[data-label="HARD"]').getAttribute('data-dirty'), 'true');
    assert.equal(await library.locator('#search').inputValue(), '外部曲');
    assert.equal(await library.locator('#sort').inputValue(), 'desc');
    assert.equal(await library.locator('.song-row.selected').getAttribute('data-song-id'), songId);
    assert.equal(await library.locator('.best-difficulty-select').inputValue(), 'EASY');
    await library.waitForFunction(() => document.querySelector('.growth-count').textContent === '第 21–40 / 62 次遊玩');
    assert.equal(await library.locator('.progress-history select[aria-label="成長履歷排序"]').inputValue(), 'asc');
    assert.equal(await history.locator('#history-song-id').inputValue(), songId);
    assert.equal(await history.locator('#history-difficulty').inputValue(), 'HARD');
    assert.equal(await history.locator('#history-player').inputValue(), 'Eithwa');
    assert.equal(await history.locator('#history-prev').isEnabled(), true);
    const deliveryCount = async () => {
      const counts = await Promise.all([library, history].map(page => page.evaluate(() =>
        Number(document.querySelector('#achievement-notifications')?.dataset.deliveryCount || 0))));
      return counts.reduce((total, count) => total + count, 0);
    };
    // A batch may be celebrated in one tab, where its second card is queued.
    await Promise.all([library, history].map(page => page.waitForFunction(() => window.recordUpdates.length === 2)));
    await sync();
    await history.waitForTimeout(3300);
    assert.equal(await deliveryCount(), 2);
    // The library refreshes once for the two-play batch; history reloads per play.
    assert.deepEqual(refreshes, {library: 1, history: 2});
    for (const page of [library, history]) {
      const updates = await page.evaluate(() => ({
        records: window.recordUpdates, storage: window.recordStorageEvents,
        broadcast: localStorage.getItem('dance-record-update'),
      }));
      assert.equal(new Set(updates.records.map(record => record.record_id)).size, 2);
      assert.equal(updates.storage, 0);
      assert.equal(updates.broadcast, null);
      for (const record of updates.records) {
        assert.deepEqual(Object.keys(record).sort(),
          ['at', 'database', 'difficulty', 'record_id', 'song_id', 'update_summary']);
      }
    }
    // Explicit publishers still broadcast once and dispatch once locally.
    await library.evaluate(() => DanceFX.publish({song_id: 1, record_id: 99999}, {idempotent: true}));
    assert.equal(await library.evaluate(() => window.recordUpdates.length), 2);
    await library.evaluate(() => DanceFX.publish({song_id: 1, record_id: 99999}));
    await history.waitForFunction(() => window.recordStorageEvents === 1);
    assert.equal(await library.evaluate(() => window.recordUpdates.length), 3);
    assert.equal(await history.evaluate(() => window.recordUpdates.length), 2);
    assert.deepEqual(dialogs, []);
    assert.deepEqual(errors, []);
    // No monitor or review page was opened during this test.
    assert.deepEqual(context.pages().map(page => new URL(page.url()).pathname).sort(), ['/', '/history']);
    // A fresh client baselines the opening snapshot, even without localStorage receipts.
    const reopened = await browser.newContext();
    const freshPage = await reopened.newPage();
    await freshPage.addInitScript(() => {
      window.storagePolls = 0;
      window.addEventListener('dance-storage-status', () => ++window.storagePolls);
    });
    await freshPage.goto(base + '/history');
    await freshPage.waitForFunction(() => window.storagePolls >= 2);
    assert.equal(await freshPage.locator('#achievement-notifications').count(), 0);
    await reopened.close();
    await context.close();
    await emptyLibraryDoesNotRetry(browser);
    await historyPageChecks(browser);
    await hiddenTabsPausePollingAndKeepDetailSelection(browser);
    await failedNotificationsDoNotBlockQueue(browser);
    await polledNotificationsAreQueued(browser, 'no-preference');
    await polledNotificationsAreQueued(browser, 'reduce');
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const [base, songId, output] = process.argv.slice(3);

async function main() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));

    // Library: the URL restores filters and the selected song.
    await page.goto(base + '/?lv_min=13&order=desc&song_id=' + songId);
    await page.waitForFunction(() => document.querySelector('#result-count').textContent === '共 1 首歌曲');
    assert.equal(await page.locator('#lv-min').inputValue(), '13');
    assert.equal(await page.locator('#sort').inputValue(), 'desc');
    await page.locator('.progress-line svg').waitFor();
    assert.equal(await page.locator('.progress-line svg circle').count(), 3);
    assert.equal(await page.locator('.progress-line svg polyline').count(), 1);
    assert.match(await page.locator('.progress-line svg').getAttribute('aria-label'), /^HARD 分數變化：3 次/);
    const ys = await page.locator('.progress-line svg circle').evaluateAll(dots => dots.map(d => Number(d.getAttribute('cy'))));
    // Second play was worse (lower on screen = larger y), third is the best (top).
    assert.ok(ys[1] > ys[0] && ys[2] < ys[0], JSON.stringify(ys));
    assert.equal(await page.locator('.song-row.selected').count(), 1);
    await page.screenshot({path: output + '/deeplinks-library.png'});

    await page.locator('#lv-max').fill('12');
    await page.waitForFunction(() => document.querySelector('#result-count').textContent === '共 0 首歌曲');
    let url = new URL(page.url());
    assert.equal(url.searchParams.get('lv_min'), '13');
    assert.equal(url.searchParams.get('lv_max'), '12');
    assert.equal(url.searchParams.get('song_id'), songId);
    await page.locator('#random-song').click();
    await page.waitForFunction(() => document.querySelector('#message').textContent.includes('沒有歌可以抽'));

    // Random pick selects a song from the current filter.
    await page.goto(base + '/?lv_min=13');
    await page.waitForFunction(() => document.querySelector('#result-count').textContent === '共 1 首歌曲');
    assert.equal(await page.locator('.detail-title').count(), 0);
    await page.locator('#random-song').click();
    await page.waitForURL(u => u.searchParams.get('song_id') === songId);
    await page.locator('.detail-title').waitFor();

    // Library → history; the toggle reveals the non-improving play.
    assert.equal(await page.getByRole('link', {name: '看遊玩次數'}).getAttribute('href'), '/plays?song_id=' + songId);
    await page.getByRole('link', {name: '看歷史成績'}).click();
    await page.waitForURL(u => u.pathname === '/history' && u.searchParams.get('song_id') === songId);
    await page.waitForFunction(() => document.querySelector('#history-count').textContent.startsWith('共 2 筆'));
    assert.equal(await page.locator('.record-row[data-update-kind="NO_UPDATE"]').count(), 0);
    assert.equal(await page.locator('#history-show-all').isChecked(), false);
    await page.getByLabel('也顯示沒有進步的紀錄').check();
    await page.waitForFunction(() => document.querySelector('#history-count').textContent.startsWith('共 3 筆'));
    assert.equal(await page.locator('.record-row[data-update-kind="NO_UPDATE"]').count(), 1);
    assert.equal(new URL(page.url()).searchParams.get('show_all'), '1');
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#history-count').textContent.startsWith('共 3 筆'));
    assert.equal(await page.locator('#history-show-all').isChecked(), true);

    // History detail lives in the URL; history links back to library and plays.
    const first = page.locator('.record-row').first();
    const recordId = await first.getAttribute('data-record-id');
    await first.locator('.record-actions button').click();
    await page.waitForURL(u => u.searchParams.get('record_id') === recordId && u.searchParams.get('show_all') === '1');
    await page.locator('#close-history-detail').click();
    await page.waitForURL(u => !u.searchParams.has('record_id'));
    assert.equal(await first.locator('.record-library-link').getAttribute('href'), '/?song_id=' + songId);
    assert.equal(await page.locator('#history-library-link').getAttribute('href'), '/?song_id=' + songId);
    await page.locator('#history-plays-link').click();

    // Plays highlights the linked song and links back to the library.
    await page.waitForURL(u => u.pathname === '/plays' && u.searchParams.get('song_id') === songId);
    const row = page.locator(`.plays-row[data-song-id="${songId}"]`);
    await row.waitFor();
    assert.equal(await row.getAttribute('aria-current'), 'true');
    assert.equal(await page.locator('.plays-row[aria-current="true"]').count(), 1);
    await row.locator('.record-library-link').click();
    await page.waitForURL(u => u.pathname === '/' && u.searchParams.get('song_id') === songId);
    await page.locator('.detail-title').waitFor();

    // Recent Update has no song filters, so LV and random are off; the category is in the URL.
    await page.goto(base + '/?category=recent');
    await page.waitForFunction(() => document.querySelector('#list-title').textContent === 'Recent Update');
    for (const id of ['#lv-min', '#lv-max', '#random-song', '#search']) {
      assert.equal(await page.locator(id).isDisabled(), true, id);
    }
    await page.getByRole('button', {name: /官方歌曲/}).click();
    await page.waitForURL(u => u.searchParams.get('category') === 'official');
    assert.equal(await page.locator('#random-song').isDisabled(), false);

    for (const width of [390, 320]) {
      await page.setViewportSize({width, height: 844});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, String(width));
    }
    await page.screenshot({path: output + '/deeplinks-mobile.png', fullPage: true});
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });

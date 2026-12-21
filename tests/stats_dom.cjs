const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require(process.argv[2]);
const [base, output] = process.argv.slice(3);

async function main() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}, acceptDownloads: true});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => {
      if (/Content Security Policy/.test(message.text())) errors.push(message.text());
    });
    const requests = [];
    page.on('request', request => requests.push(new URL(request.url()).host));
    await page.goto(base + '/stats');
    await page.waitForSelector('#stats-today .stats-card');

    // Today summary: 3 plays, 2 new lamps, 1 EX gain, with links into the library detail.
    assert.deepEqual(await page.locator('#stats-today .stats-card-value').allTextContents(), ['3', '2', '1']);
    assert.match(await page.locator('#stats-today-note').textContent(), /今天玩了 3 次/);
    const lampItems = page.locator('#stats-today-lists .stats-target-card').nth(0).locator('.stats-chart-item');
    assert.equal(await lampItems.count(), 2);
    assert.match(await lampItems.nth(0).textContent(), /Silly-Go-Round.*HARD LV 18 · CLEAR → AC/);
    const songId = await lampItems.nth(0).getAttribute('data-song-id');
    assert.equal(await lampItems.nth(0).locator('a').getAttribute('href'), '/?song_id=' + songId);
    assert.match(await page.locator('#stats-today-lists').textContent(), /EX 1444 → 1491（\+47）/);
    assert.equal(await page.locator('#stats-sessions > .stats-session').count(), 4);
    assert.match(await page.locator('#stats-sessions-note').textContent(), /30 分鐘/);

    // Targets: one chart close to AC, one close to ACP.
    const targets = page.locator('#stats-targets .stats-target-card');
    assert.match(await targets.nth(0).textContent(), /差一點就 AC（共 1 譜）.*NORMAL LV 12 · BAD\+MISS 最少 2 個/);
    assert.match(await targets.nth(1).textContent(), /差一點就 ACP（共 1 譜）.*HARD LV 18 · COOL 最少 3 個/);

    // The library link opens the song detail.
    await targets.nth(1).locator('a').click();
    await page.waitForURL(url => url.pathname === '/' && url.searchParams.get('song_id') === songId);
    await page.waitForSelector('.song-row.selected');
    assert.equal(await page.locator('.song-row.selected').getAttribute('data-song-id'), songId);
    await page.goto(base + '/stats');
    await page.waitForSelector('#stats-level-matrix .stats-lv-tile');

    // LV 1-25 matrix by default, full table behind the toggle.
    const tiles = page.locator('#stats-level-matrix .stats-lv-tile');
    assert.equal(await tiles.count(), 25);
    assert.equal(await page.locator('#stats-level-table-wrap').isHidden(), true);
    const lv18 = page.locator('.stats-lv-tile[data-level="18"]');
    assert.equal(await lv18.locator('.stats-lv-value').textContent(), '1 / 1');
    assert.equal(await page.locator('.stats-lv-tile[data-level="1"]').getAttribute('class'), 'stats-lv-tile is-empty');
    await page.locator('#stats-level-toggle').click();
    assert.equal(await page.locator('#stats-level-toggle').getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('#stats-level-matrix-wrap').isHidden(), true);
    assert.deepEqual(await page.locator('#stats-level-rows td[data-label="LV"]').allTextContents(),
      ['LV 3', 'LV 7', 'LV 9', 'LV 10', 'LV 12', 'LV 18']);
    await page.locator('#stats-level-toggle').click();
    assert.equal(await tiles.count(), 25);

    // Bars use exact shares: 1 AC chart of 7 is 14.29%, not a 5% step.
    const acWidth = await page.locator('#stats-overall-lamps .stats-seg-ac').evaluate(node => node.style.width);
    assert.ok(Math.abs(parseFloat(acWidth) - 100 / 7) < 0.01, acWidth);
    const heights = await page.locator('.stats-day-fill').evaluateAll(nodes => nodes.map(n => n.style.height));
    assert.ok(heights.includes('100%'), heights.join(','));
    assert.equal(await page.locator('[class*="pct-"], [class*="bar-h-"]').count(), 0);

    // The PNG card is drawn locally and downloaded; no request leaves loopback.
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.locator('#stats-card-download').click(),
    ]);
    assert.equal(download.suggestedFilename(), 'dance-today.png');
    const file = output + '/dance-today.png';
    await download.saveAs(file);
    assert.deepEqual([...fs.readFileSync(file).subarray(0, 8)], [137, 80, 78, 71, 13, 10, 26, 10]);
    assert.deepEqual([...new Set(requests)], [new URL(base).host]);

    await page.screenshot({path: output + '/stats-desktop.png', fullPage: true});
    for (const width of [390, 320]) {
      await page.setViewportSize({width, height: 844});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, 'overflow at ' + width);
    }
    await page.screenshot({path: output + '/stats-mobile.png', fullPage: true});
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });

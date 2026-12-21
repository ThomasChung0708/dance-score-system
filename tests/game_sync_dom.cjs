const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const base = process.argv[3], gameDir = process.argv[4], privatePath = process.argv[5];

async function openDialog(page) {
  await page.goto(base);
  await page.locator('#game-button').click();
  await page.locator('#game-dialog[open]').waitFor();
  await page.locator('#game-skipped-list li').first().waitFor();
}

async function skippedListCopyAndRescan(browser) {
  const context = await browser.newContext({permissions: ['clipboard-read', 'clipboard-write']});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await openDialog(page);
  const rows = page.locator('#game-skipped-list li');
  assert.equal(await rows.count(), 1);
  assert.equal(await rows.locator('strong').textContent(), 'Silly-Go-Round');
  const meta = await rows.locator('.game-skipped-meta').textContent();
  for (const text of ['HARD LV18', 'A++', '判定 746 / 整首 747', '連線', '第 0 位元組']) {
    assert.ok(meta.includes(text), meta);
  }
  assert.match(await rows.locator('.game-skipped-reason').textContent(), /^沒存：.*746/);
  assert.equal(await page.locator('#game-skipped-title').textContent(), '沒存進來的紀錄');

  await page.locator('#game-copy-report').click();
  await page.waitForFunction(() => document.querySelector('#game-result').textContent.startsWith('已複製回報'));
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  assert.ok(copied.includes('Silly-Go-Round'), copied);
  assert.ok(!copied.toLowerCase().includes(privatePath.toLowerCase()), copied);
  assert.ok(!copied.includes('Eithwa'), copied);
  assert.equal(await page.locator('#game-report').isHidden(), true);

  await page.locator('#game-rescan').click();
  await page.waitForFunction(() => document.querySelector('#game-result').textContent.includes('1 筆沒存進來'));
  assert.ok((await page.locator('#game-result').textContent()).includes('沒有新成績'));
  assert.equal(await page.locator('#game-rescan').textContent(), '從頭再讀一次');
  assert.equal(await rows.count(), 1);
  assert.deepEqual(errors, []);
  await context.close();
}

async function copyFallsBackToSelectableText(browser) {
  const context = await browser.newContext();
  const page = await context.newPage();
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {value: {writeText: () => Promise.reject(new Error('denied'))}});
  });
  await openDialog(page);
  await page.locator('#game-copy-report').click();
  await page.waitForFunction(() => document.querySelector('#game-result').textContent.includes('Ctrl+C'));
  assert.equal(await page.locator('#game-report').isVisible(), true);
  assert.ok((await page.locator('#game-report').inputValue()).includes('Silly-Go-Round'));
  await context.close();
}

async function folderPickerFillsTheBoxAndSaves(browser) {
  const context = await browser.newContext();
  const page = await context.newPage();
  let picked = null;
  await page.route('**/api/game/pick-folder', route => route.fulfill({json: {game_dir: picked}}));
  await openDialog(page);
  await page.locator('#game-dir').fill('typed by hand');
  // Cancelling the Windows window keeps what was there.
  await page.locator('#game-pick').click();
  await page.waitForFunction(() => !document.querySelector('#game-pick').disabled);
  assert.equal(await page.locator('#game-dir').inputValue(), 'typed by hand');
  picked = gameDir;
  const saved = page.waitForRequest(request => new URL(request.url()).pathname === '/api/game/settings');
  await page.locator('#game-pick').click();
  assert.deepEqual(JSON.parse((await saved).postData()), {game_dir: gameDir});
  await page.waitForFunction(() => document.querySelector('#game-result').textContent.startsWith('已同步'));
  assert.equal(await page.locator('#game-dir').inputValue(), gameDir);
  assert.equal(await page.locator('#game-pick').textContent(), '選資料夾…');
  await context.close();
}

async function main() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    await skippedListCopyAndRescan(browser);
    await copyFallsBackToSelectableText(browser);
    await folderPickerFillsTheBoxAndSaves(browser);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exit(1);
});

const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const [base, version, releasesUrl] = process.argv.slice(3);

async function main() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('response', response => {
      if (response.status() >= 400) errors.push(response.status() + ' ' + response.url());
    });
    await page.goto(base + '/');
    assert.equal(await page.locator('#game-dialog a[href="/maintenance"]').count(), 1);
    await page.goto(base + '/maintenance');
    await page.waitForFunction(v => document.querySelector('#app-version').textContent === v, version);
    assert.match(await page.locator('#database-size').textContent(), /MB$/);
    assert.equal(await page.locator('#backup-size').textContent(), '0 份，共 0 KB');
    assert.equal(await page.locator('#update-banner').isHidden(), true);

    await page.locator('#compact').click();
    await page.waitForFunction(() => document.querySelector('#compact-result').textContent.includes('整理好了'));
    assert.match(await page.locator('#compact-result').textContent(), /MB → \d+ KB。成績都還在。/);
    assert.equal(await page.locator('#backup-size').textContent().then(t => t.startsWith('1 份')), true);
    assert.equal(await page.locator('#compact').isEnabled(), true);

    await page.locator('#check-update').click();
    await page.waitForSelector('#update-banner:not([hidden])');
    assert.match(await page.locator('#update-banner').textContent(), /有新版 9\.0\.0 了/);
    assert.equal(await page.locator('#update-banner a').getAttribute('href'), releasesUrl);
    assert.equal(await page.locator('#update-banner a').getAttribute('rel'), 'noopener noreferrer');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exit(1);
});

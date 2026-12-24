const assert = require('node:assert/strict');
const {chromium} = require(process.argv[2]);
const [base, version, releasesUrl, mode, expectedError] = process.argv.slice(3);

async function main() {
  const browser = await chromium.launch({headless: true, channel: 'msedge'});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    const errors = [];
    let restarting = false;
    const allowCheckError502 = mode === 'check-error';
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', msg => {
      if (msg.type() === 'error') {
        const text = msg.text();
        const url = (msg.location() && msg.location().url) || '';
        if (url.endsWith('/favicon.ico') && text.includes('404')) return;
        if (restarting && text.includes('ERR_CONNECTION_REFUSED')) return;
        if (allowCheckError502 && text.includes('502')) return;
        errors.push('console.error: ' + text + (url ? ' (' + url + ')' : ''));
      }
    });
    page.on('response', response => {
      if (allowCheckError502 && response.status() === 502 && response.url().endsWith('/api/maintenance/check-update')) {
        return;
      }
      if (response.status() >= 400) errors.push(response.status() + ' ' + response.url());
    });
    await page.goto(base + '/');
    assert.equal(await page.locator('#game-dialog a[href="/maintenance"]').count(), 1);
    await page.goto(base + '/maintenance');
    await page.waitForFunction(v => document.querySelector('#app-version').textContent === v, version);
    assert.match(await page.locator('#database-size').textContent(), /MB$/);
    assert.equal(await page.locator('#backup-size').textContent(), '0 份，共 0 KB');
    assert.equal(await page.locator('#update-banner').isHidden(), true);

    if (mode === 'check-error') {
      await page.locator('#check-update').click();
      await page.waitForSelector('#maintenance-message:not([hidden])');
      await page.waitForSelector('#update-banner:not([hidden])');
      assert.equal(await page.locator('#maintenance-message').textContent(), expectedError);
      const bannerText = await page.locator('#update-banner').textContent();
      assert.match(bannerText, /data 資料夾不要動/);
      const link = page.locator('#update-banner a');
      assert.equal(await link.count(), 1);
      assert.equal(await link.getAttribute('href'), releasesUrl);
      assert.equal(await link.getAttribute('target'), '_blank');
      assert.equal(await link.getAttribute('rel'), 'noopener noreferrer');
      assert.deepEqual(errors, []);
      return;
    }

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

    if (mode === 'auto-update') {
      const applyButton = page.locator('#apply-update');
      assert.equal(await applyButton.count(), 1);
      assert.equal(await applyButton.textContent(), '一鍵更新並重開');
      assert.equal(await page.locator('#update-banner a').textContent(), '或打開下載頁自己換');

      const applyRequest = page.waitForRequest(
        req => req.url().endsWith('/api/maintenance/apply-update') && req.method() === 'POST',
      );
      restarting = true;
      await applyButton.click();
      await applyRequest;
      await page.waitForFunction(
        () => document.querySelector('#update-banner').textContent.includes('正在換成新版並重新打開'),
        null,
        {timeout: 10000},
      );
      await page.waitForURL(
        url => url.pathname === '/maintenance' && url.searchParams.get('updated') === '1',
        {timeout: 20000},
      );
      restarting = false;
      await page.waitForFunction(() => document.querySelector('#app-version').textContent === '9.0.0');
      await page.waitForSelector('#update-banner:not([hidden])');
      assert.equal(
        await page.locator('#update-banner').textContent(),
        '更新好了！現在是 9.0.0 最新版，你的成績都還在。',
      );
    }

    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exit(1);
});

'use strict';
(() => {
  const {token, $, element, api} = window.DanceCommon;
  const POLL_INTERVAL_MS = 800;
  const RESTART_TIMEOUT_MS = 35000;
  const DEFAULT_RELEASES_URL = 'https://github.com/ThomasChung0708/dance-score-system/releases/latest';
  let canSelfUpdate = false;
  let releasesUrl = DEFAULT_RELEASES_URL;

  function size(bytes) {
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
    return (bytes / 1024 / 1024).toFixed(1) + ' MB';
  }

  function showError(error) {
    $('maintenance-message').textContent = error.message;
    $('maintenance-message').hidden = false;
  }

  function externalLink(url, label) {
    const link = element('a', '', label);
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
  }

  function renderManualFallbackBanner(url, leadText) {
    const banner = $('update-banner');
    banner.className = 'message';
    const textNode = element('p', 'update-banner-text');
    textNode.append(
      leadText,
      externalLink(url || releasesUrl, '打開 GitHub 下載頁'),
      '，下載最新的 DanceScore.exe 蓋掉原本的檔案就好（data 資料夾不要動，成績都還在）。',
    );
    banner.replaceChildren(textNode);
    banner.hidden = false;
  }

  function render(status) {
    canSelfUpdate = Boolean(status.can_self_update);
    if (status.releases_url) releasesUrl = status.releases_url;
    $('app-version').textContent = status.version;
    $('database-size').textContent = size(status.database_bytes);
    $('wal-size').textContent = size(status.wal_bytes);
    $('backup-size').textContent = status.backup_count + ' 份，共 ' + size(status.backup_bytes);
  }

  function showUpdatedBanner(version) {
    const banner = $('update-banner');
    banner.className = 'message success';
    banner.replaceChildren('更新好了！現在是 ' + version + ' 最新版，你的成績都還在。');
    banner.hidden = false;
    $('update-result').textContent = '已經換成最新版。';
  }

  function sleep(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
  }

  async function waitForRestart(targetReleasesUrl, textNode, actionsNode) {
    const deadline = Date.now() + RESTART_TIMEOUT_MS;
    await sleep(POLL_INTERVAL_MS);
    while (Date.now() < deadline) {
      try {
        const response = await fetch('/maintenance', {cache: 'no-store'});
        if (response.ok) {
          const html = await response.text();
          if (html.includes('name="dance-token"') && !html.includes(token)) {
            window.location.replace('/maintenance?updated=1');
            return;
          }
        }
      } catch (_error) {
        // Server is restarting; keep polling until the restarted instance responds.
      }
      await sleep(POLL_INTERVAL_MS);
    }
    textNode.textContent = '新版可能已經在新分頁打開；如果沒有，可以點「打開下載頁」手動下載蓋過去（data 資料夾不要動）。';
    $('update-result').textContent = '等太久沒看到原分頁回來，請確認是否已在新分頁開啟。';
    actionsNode.replaceChildren(externalLink(targetReleasesUrl || releasesUrl, '打開下載頁'));
    $('check-update').disabled = false;
  }

  async function applyUpdate(button, textNode, actionsNode, targetReleasesUrl) {
    const effectiveUrl = targetReleasesUrl || releasesUrl;
    button.disabled = true;
    $('check-update').disabled = true;
    $('compact').disabled = true;
    $('maintenance-message').hidden = true;
    textNode.textContent = '正在下載新版並檢查檔案，請等一下（不要關掉黑色視窗）…';
    $('update-result').textContent = '正在下載新版…';
    try {
      const result = await api('/api/maintenance/apply-update', {});
      if (!result || result.status !== 'restarting') {
        throw new Error('沒有收到重開通知，請打開下載頁手動更新。');
      }
      textNode.textContent = '下載好了！正在換成新版並重新打開，這頁等一下會自己刷新…';
      $('update-result').textContent = '正在重開成新版…';
      await waitForRestart(result.releases_url || effectiveUrl, textNode, actionsNode);
    } catch (error) {
      showError(error);
      textNode.textContent = '自動下載更新沒有成功，原本的程式都還在。你可以再試一次，或點右邊連結打開 GitHub 下載頁手動換掉 DanceScore.exe（data 資料夾不要動）。';
      $('update-result').textContent = '更新沒有完成，原本的程式都還在。';
      actionsNode.replaceChildren(button, externalLink(effectiveUrl, '打開 GitHub 下載頁'));
      button.disabled = false;
      $('check-update').disabled = false;
      $('compact').disabled = false;
    }
  }

  async function busy(button, label, work, onError) {
    const original = button.textContent;
    button.disabled = true;
    button.textContent = label;
    $('maintenance-message').hidden = true;
    try {
      await work();
    } catch (error) {
      showError(error);
      if (onError) onError(error);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  $('compact').addEventListener('click', () => busy($('compact'), '整理中，請不要關掉…', async () => {
    $('compact-result').textContent = '正在備份、整理、檢查…';
    const result = await api('/api/maintenance/compact', {});
    render(result.after);
    const total = data => data.database_bytes + data.wal_bytes;
    $('compact-result').textContent = (result.backup ? '整理好了！' : '本來就很乾淨了。') +
      ' ' + size(total(result.before)) + ' → ' + size(total(result.after)) + '。成績都還在。';
  }));

  $('check-update').addEventListener('click', () => busy($('check-update'), '查詢中…', async () => {
    const result = await api('/api/maintenance/check-update', {});
    if (result.releases_url) releasesUrl = result.releases_url;
    const banner = $('update-banner');
    banner.className = 'message';
    if (!result.newer) {
      banner.hidden = true;
      $('update-result').textContent = '你用的已經是最新版（' + result.latest + '）。';
      return;
    }
    $('update-result').textContent = '有新版！';
    if (result.can_auto_update) {
      const textNode = element(
        'p',
        'update-banner-text',
        '有新版 ' + result.latest + ' 了（你現在是 ' + result.current + '）。',
      );
      const actionsNode = element('div', 'update-banner-actions');
      const applyButton = element('button', 'primary', '一鍵更新並重開');
      applyButton.type = 'button';
      applyButton.id = 'apply-update';
      const fallbackLink = externalLink(result.releases_url, '或打開下載頁自己換');
      actionsNode.append(applyButton, fallbackLink);
      banner.replaceChildren(textNode, actionsNode);
      applyButton.addEventListener('click', () => applyUpdate(
        applyButton,
        textNode,
        actionsNode,
        result.releases_url,
      ));
    } else {
      const link = externalLink(result.releases_url, '打開下載頁');
      if (!canSelfUpdate) {
        banner.replaceChildren(
          '有新版 ' + result.latest + ' 了（你現在是 ' + result.current + '）。目前不是用 DanceScore.exe 開啟，請',
          link,
          '手動更新。',
        );
      } else {
        banner.replaceChildren(
          '有新版 ' + result.latest + ' 了（你現在是 ' + result.current + '）。新版檔案還在準備中，請稍後再按一次，或',
          link,
          '自己換掉 DanceScore.exe（data 資料夾不要動）。',
        );
      }
    }
    banner.hidden = false;
  }, () => {
    $('update-result').textContent = '暫時無法自動檢查新版，請點下方連結手動下載。';
    renderManualFallbackBanner(
      releasesUrl,
      '無法自動檢查新版，但你可以直接用瀏覽器手動更新：先點',
    );
  }));

  const updated = new URLSearchParams(window.location.search).get('updated') === '1';
  api('/api/maintenance').then(status => {
    render(status);
    if (updated) showUpdatedBanner(status.version);
  }, showError);
})();

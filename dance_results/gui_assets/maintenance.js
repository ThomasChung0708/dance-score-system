'use strict';
(() => {
  const {$, element, api} = window.DanceCommon;

  function size(bytes) {
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
    return (bytes / 1024 / 1024).toFixed(1) + ' MB';
  }

  function showError(error) {
    $('maintenance-message').textContent = error.message;
    $('maintenance-message').hidden = false;
  }

  function render(status) {
    $('app-version').textContent = status.version;
    $('database-size').textContent = size(status.database_bytes);
    $('wal-size').textContent = size(status.wal_bytes);
    $('backup-size').textContent = status.backup_count + ' 份，共 ' + size(status.backup_bytes);
  }

  async function busy(button, label, work) {
    const original = button.textContent;
    button.disabled = true;
    button.textContent = label;
    $('maintenance-message').hidden = true;
    try {
      await work();
    } catch (error) {
      showError(error);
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
    const banner = $('update-banner');
    if (!result.newer) {
      banner.hidden = true;
      $('update-result').textContent = '你用的已經是最新版（' + result.latest + '）。';
      return;
    }
    $('update-result').textContent = '有新版！';
    const link = element('a', '', '打開下載頁');
    link.href = result.releases_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    banner.replaceChildren(
      '有新版 ' + result.latest + ' 了（你現在是 ' + result.current + '）。',
      link,
      '，照頁面上的步驟換掉 DanceScore.exe 就好。',
    );
    banner.hidden = false;
  }));

  api('/api/maintenance').then(render, showError);
})();

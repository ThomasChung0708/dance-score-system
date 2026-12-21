'use strict';
// Helpers shared by every page. Load before the page scripts.
window.DanceCommon = (() => {
  const token = document.querySelector('meta[name="dance-token"]').content;
  const $ = id => document.getElementById(id);

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  async function api(path, body, signal) {
    const options = {headers: {'X-Dance-Token': token}, signal};
    if (body !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '操作失敗，請重新載入。');
    return data;
  }

  // Disables the button while the file downloads; rejects with the server's error message.
  async function downloadExport(path, filename, button) {
    const label = button.textContent;
    button.disabled = true;
    button.textContent = '準備中…';
    try {
      const response = await fetch(path, {headers: {'X-Dance-Token': token}});
      if (!response.ok) {
        let message = '下載失敗';
        try {
          const data = await response.json();
          if (data && data.error) message = data.error;
        } catch (_error) {}
        throw new Error(message);
      }
      const url = URL.createObjectURL(await response.blob());
      const link = element('a');
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  }

  function localTime(value) {
    const date = new Date(value);
    return !value || Number.isNaN(date.valueOf()) ? '時間未知' :
      date.toLocaleString(undefined, {timeZoneName: 'short'});
  }

  return {token, $, element, api, downloadExport, localTime};
})();

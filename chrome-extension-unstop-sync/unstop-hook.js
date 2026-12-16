(() => {
  if (window.__devengersUnstopHookLoaded) return;
  window.__devengersUnstopHookLoaded = true;

  function looksLikeRegistrationCsv(text) {
    if (typeof text !== 'string' || text.length < 40) return false;
    const firstLine = text.slice(0, 400).toLowerCase();
    return (
      firstLine.includes('registration id') ||
      (firstLine.includes('ref code') && firstLine.includes('reg. status')) ||
      (firstLine.includes("candidate's email") && firstLine.includes('reg. status'))
    );
  }

  function emitCsv(csvText, sourceTag) {
    if (!looksLikeRegistrationCsv(csvText)) return;
    window.postMessage({
      source: 'devengers-unstop-hook',
      type: 'CSV_CAPTURED',
      csvText,
      capturedVia: sourceTag
    }, '*');
  }

  // 1. Hook URL.createObjectURL(blob) in case Unstop builds CSV Blob client-side
  const origCreateObjectURL = URL.createObjectURL.bind(URL);
  URL.createObjectURL = function patchedCreateObjectURL(obj) {
    const res = origCreateObjectURL(obj);
    try {
      if (obj instanceof Blob && obj.size > 0 && obj.size < 25 * 1024 * 1024) {
        const mime = (obj.type || '').toLowerCase();
        if (mime.includes('csv') || mime.includes('text') || mime.includes('excel') || mime === '' || mime === 'application/octet-stream') {
          obj.text().then((txt) => emitCsv(txt, 'blob')).catch(() => {});
        }
      }
    } catch (_) {}
    return res;
  };

  // 2. Hook window.fetch responses
  const origFetch = window.fetch.bind(window);
  window.fetch = async function patchedFetch(...args) {
    const resp = await origFetch(...args);
    try {
      const ct = (resp.headers.get('content-type') || '').toLowerCase();
      const urlStr = String((args[0] && args[0].url) || args[0] || '').toLowerCase();
      if (ct.includes('csv') || urlStr.includes('download') || urlStr.includes('registration') || urlStr.includes('export')) {
        const clone = resp.clone();
        clone.text().then((txt) => emitCsv(txt, 'fetch')).catch(() => {});
      }
    } catch (_) {}
    return resp;
  };

  // 3. Hook XMLHttpRequest responses (Angular / axios downloads)
  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function patchedOpen(method, url, ...rest) {
    this.__devengersUrl = String(url || '');
    return origOpen.call(this, method, url, ...rest);
  };
  XMLHttpRequest.prototype.send = function patchedSend(...args) {
    this.addEventListener('load', () => {
      try {
        if (this.responseType === '' || this.responseType === 'text') {
          emitCsv(this.responseText, 'xhr-text');
        } else if (this.responseType === 'blob' && this.response instanceof Blob && this.response.size < 25 * 1024 * 1024) {
          this.response.text().then((txt) => emitCsv(txt, 'xhr-blob')).catch(() => {});
        } else if (this.responseType === 'arraybuffer' && this.response instanceof ArrayBuffer && this.response.byteLength < 25 * 1024 * 1024) {
          const txt = new TextDecoder('utf-8').decode(this.response);
          emitCsv(txt, 'xhr-buffer');
        }
      } catch (_) {}
    });
    return origSend.apply(this, args);
  };
})();

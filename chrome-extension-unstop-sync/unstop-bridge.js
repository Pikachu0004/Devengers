(() => {
  if (window.__devengersUnstopBridgeLoaded) return;
  window.__devengersUnstopBridgeLoaded = true;

  // Relay in-memory CSV captured from MAIN world hook to service worker
  window.addEventListener('message', async (event) => {
    if (event.source !== window || !event.data || event.data.source !== 'devengers-unstop-hook') return;
    if (event.data.type === 'CSV_CAPTURED' && event.data.csvText) {
      try {
        await chrome.runtime.sendMessage({
          type: 'PROCESS_UNSTOP_CSV',
          csvText: event.data.csvText,
          capturedVia: event.data.capturedVia || 'hook',
          pageUrl: window.location.href
        });
      } catch (_) {}
    }
  });

  function findDownloadRegistrationsControl() {
    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]'));
    for (const el of candidates) {
      const label = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase();
      if (label === 'download registrations' || label.includes('download registrations')) {
        return el;
      }
    }
    return null;
  }

  async function waitAndClickDownload(timeoutMs = 15000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      const btn = findDownloadRegistrationsControl();
      if (btn) {
        btn.click();
        return { clicked: true, label: (btn.innerText || '').trim() };
      }
      await new Promise((r) => setTimeout(r, 600));
    }
    return { clicked: false, error: 'Download Registrations button not found on this Unstop page.' };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || message.action !== 'TRIGGER_UNSTOP_DOWNLOAD') return false;
    (async () => {
      const result = await waitAndClickDownload(15000);
      sendResponse(result);
    })();
    return true;
  });

  // Notify SW once Unstop organizer page finishes rendering Download Registrations button inside daily sync window
  (async () => {
    if (!window.location.href.includes('all-registrations')) return;
    const start = Date.now();
    while (Date.now() - start < 10000) {
      if (findDownloadRegistrationsControl()) {
        try {
          await chrome.runtime.sendMessage({ type: 'UNSTOP_MANAGE_PAGE_READY' });
        } catch (_) {}
        return;
      }
      await new Promise((r) => setTimeout(r, 700));
    }
  })();
})();

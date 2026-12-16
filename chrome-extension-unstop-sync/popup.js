const DEFAULTS = {
  apiBase: 'https://www.devengers.org',
  eventSlug: 'hackdevengers-30',
  unstopOppId: '1857389',
  intervalMinutes: 60,
  webhookSecret: '',
  autoSyncEnabled: true,
  autoOpenTab: true
};

async function loadState() {
  const data = await chrome.storage.local.get(null);
  const cfg = { ...DEFAULTS, ...data };

  document.getElementById('apiBase').value = cfg.apiBase;
  document.getElementById('eventSlug').value = cfg.eventSlug;
  document.getElementById('unstopOppId').value = cfg.unstopOppId;
  document.getElementById('intervalMinutes').value = cfg.intervalMinutes;
  document.getElementById('webhookSecret').value = cfg.webhookSecret;
  document.getElementById('autoSyncEnabled').checked = Boolean(cfg.autoSyncEnabled);
  document.getElementById('autoOpenTab').checked = Boolean(cfg.autoOpenTab);

  renderStatus(data);
}

function renderStatus(data) {
  const box = document.getElementById('sync-status-box');
  if (data.lastSyncStatus === 'success') {
    const dt = data.lastSyncedAt ? new Date(data.lastSyncedAt).toLocaleTimeString() : 'Just now';
    box.innerHTML = `
      <div class="ok">✓ Synced at ${dt}</div>
      <div>Complete Rows: <strong>${(data.lastCompleteRows || 0).toLocaleString()}</strong> &bull; Ref Tags: <strong>${data.lastUniqueCodes || 0}</strong></div>
      <div>Matched Referrers: <strong>${data.lastMatchedParticipants || 0}</strong></div>
    `;
  } else if (data.lastSyncStatus === 'error') {
    box.innerHTML = `
      <div class="err">! Last Sync Failed</div>
      <div>${escapeText(data.lastError || 'Unknown error')}</div>
    `;
  } else {
    box.innerHTML = `<div>Ready. Keep Chrome signed into Unstop &amp; Devengers Admin, then click <strong>Sync Now</strong> or leave hourly timer active.</div>`;
  }
}

function escapeText(str) {
  const div = document.createElement('div');
  div.textContent = str;
  return div.innerHTML;
}

async function saveSettings() {
  const settings = {
    apiBase: document.getElementById('apiBase').value.trim() || DEFAULTS.apiBase,
    eventSlug: document.getElementById('eventSlug').value.trim() || DEFAULTS.eventSlug,
    unstopOppId: document.getElementById('unstopOppId').value.trim() || DEFAULTS.unstopOppId,
    intervalMinutes: Math.max(5, Number(document.getElementById('intervalMinutes').value) || 60),
    webhookSecret: document.getElementById('webhookSecret').value.trim(),
    autoSyncEnabled: document.getElementById('autoSyncEnabled').checked,
    autoOpenTab: document.getElementById('autoOpenTab').checked
  };
  await chrome.runtime.sendMessage({ type: 'UPDATE_SETTINGS', settings });
  const btn = document.getElementById('saveBtn');
  btn.textContent = '✓ Saved';
  setTimeout(() => { btn.textContent = 'Save Settings'; }, 1500);
}

document.getElementById('saveBtn').addEventListener('click', saveSettings);

document.getElementById('syncNowBtn').addEventListener('click', async () => {
  await saveSettings();
  const btn = document.getElementById('syncNowBtn');
  const box = document.getElementById('sync-status-box');
  btn.disabled = true;
  btn.textContent = 'Syncing with Unstop...';
  box.textContent = 'Triggering Download Registrations on Unstop...';

  const res = await chrome.runtime.sendMessage({ type: 'RUN_SYNC_NOW' });
  setTimeout(async () => {
    const fresh = await chrome.storage.local.get(null);
    renderStatus(fresh);
    btn.disabled = false;
    btn.textContent = '↻ Sync Unstop Registrations Now';
    if (res && res.error && fresh.lastSyncStatus !== 'success') {
      box.innerHTML = `<div class="err">! ${escapeText(res.error)}</div>`;
    }
  }, 3500);
});

document.getElementById('manualCsvInput').addEventListener('change', async (e) => {
  const file = e.target.files && e.target.files[0];
  if (!file) return;
  await saveSettings();
  const box = document.getElementById('sync-status-box');
  box.textContent = `Parsing ${file.name}...`;
  const csvText = await file.text();
  const res = await chrome.runtime.sendMessage({
    type: 'PROCESS_UNSTOP_CSV',
    csvText,
    capturedVia: 'manual_file'
  });
  const fresh = await chrome.storage.local.get(null);
  renderStatus(fresh);
  if (res && res.error) {
    box.innerHTML = `<div class="err">! ${escapeText(res.error)}</div>`;
  }
});

document.addEventListener('DOMContentLoaded', loadState);

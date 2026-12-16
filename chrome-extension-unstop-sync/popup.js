const DEFAULTS = {
  apiBase: 'https://www.devengers.org',
  eventSlug: 'hackdevengers-30',
  unstopOppId: '1857389',
  windowStartHour: 9,
  windowEndHour: 11,
  webhookSecret: '',
  autoSyncEnabled: true,
  autoOpenTab: true
};

function fmtHour(h) {
  const hr = Number(h);
  if (hr === 0) return '12AM';
  if (hr === 12) return '12PM';
  return hr < 12 ? `${hr}AM` : `${hr - 12}PM`;
}

function getTodayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

async function loadState() {
  const data = await chrome.storage.local.get(null);
  const cfg = { ...DEFAULTS, ...data };

  document.getElementById('apiBase').value = cfg.apiBase;
  document.getElementById('eventSlug').value = cfg.eventSlug;
  document.getElementById('unstopOppId').value = cfg.unstopOppId;
  document.getElementById('windowStartHour').value = String(cfg.windowStartHour);
  document.getElementById('windowEndHour').value = String(cfg.windowEndHour);
  document.getElementById('webhookSecret').value = cfg.webhookSecret;
  document.getElementById('autoSyncEnabled').checked = Boolean(cfg.autoSyncEnabled);
  document.getElementById('autoOpenTab').checked = Boolean(cfg.autoOpenTab);
  const pill = document.getElementById('headerWindowPill');
  if (pill) pill.textContent = `Daily ${fmtHour(cfg.windowStartHour)}–${fmtHour(cfg.windowEndHour)}`;

  renderStatus(data);
}

function renderStatus(data) {
  const box = document.getElementById('sync-status-box');
  const today = getTodayStr();
  const syncedToday = data.lastSyncedDate === today;
  if (data.lastSyncStatus === 'success') {
    const dt = data.lastSyncedAt ? new Date(data.lastSyncedAt).toLocaleTimeString() : 'Just now';
    box.innerHTML = `
      <div class="ok">${syncedToday ? '✓ Daily Sync Complete Today' : '⏳ Pending Today'} (Last: ${dt})</div>
      <div>Complete Rows: <strong>${(data.lastCompleteRows || 0).toLocaleString()}</strong> &bull; Ref Tags: <strong>${data.lastUniqueCodes || 0}</strong></div>
      <div>Matched Referrers: <strong>${data.lastMatchedParticipants || 0}</strong></div>
    `;
  } else if (data.lastSyncStatus === 'error') {
    box.innerHTML = `
      <div class="err">! Last Sync Failed</div>
      <div>${escapeText(data.lastError || 'Unknown error')}</div>
    `;
  } else {
    box.innerHTML = `<div>Ready. Whenever you sign into Unstop inside your daily window, today's registrations sync automatically once every 24h.</div>`;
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
    windowStartHour: Number(document.getElementById('windowStartHour').value),
    windowEndHour: Number(document.getElementById('windowEndHour').value),
    webhookSecret: document.getElementById('webhookSecret').value.trim(),
    autoSyncEnabled: document.getElementById('autoSyncEnabled').checked,
    autoOpenTab: document.getElementById('autoOpenTab').checked
  };
  const pill = document.getElementById('headerWindowPill');
  if (pill) pill.textContent = `Daily ${fmtHour(settings.windowStartHour)}–${fmtHour(settings.windowEndHour)}`;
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

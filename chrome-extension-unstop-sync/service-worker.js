const ALARM_NAME = 'devengers_daily_window_check';
const DEFAULT_SETTINGS = {
  apiBase: 'https://www.devengers.org',
  eventSlug: 'hackdevengers-30',
  unstopOppId: '1857389',
  webhookSecret: '',
  autoSyncEnabled: true,
  autoOpenTab: true,
  windowStartHour: 9,
  windowEndHour: 23
};

function getLocalTodayDateStr() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function isInsideDailyWindow(hour, startHour, endHour) {
  const s = Number(startHour);
  const e = Number(endHour);
  if (s === e) return true;
  if (s < e) return hour >= s && hour < e;
  return hour >= s || hour < e;
}

async function getSettings() {
  const stored = await chrome.storage.local.get(Object.keys(DEFAULT_SETTINGS));
  return { ...DEFAULT_SETTINGS, ...stored };
}

async function ensureAlarm() {
  const settings = await getSettings();
  await chrome.alarms.clear(ALARM_NAME);
  if (settings.autoSyncEnabled) {
    // Check every 15 minutes during browser session so the daily 9AM-11 sync fires promptly once per day
    await chrome.alarms.create(ALARM_NAME, { periodInMinutes: 15 });
  }
}

async function maybeRunDailySync(reason = 'alarm') {
  const settings = await getSettings();
  if (!settings.autoSyncEnabled) return { skipped: 'disabled' };

  const today = getLocalTodayDateStr();
  const state = await chrome.storage.local.get(['lastSyncedDate', 'lastAttemptAt', 'lastSyncStatus']);
  if (state.lastSyncedDate === today) {
    await chrome.action.setBadgeText({ text: 'DONE' });
    await chrome.action.setBadgeBackgroundColor({ color: '#16A34A' });
    return { skipped: 'already_synced_today' };
  }

  const nowHour = new Date().getHours();
  if (!isInsideDailyWindow(nowHour, settings.windowStartHour, settings.windowEndHour)) {
    return { skipped: 'outside_window', nowHour };
  }

  // Avoid retrying too aggressively inside a 10-min cooldown if not ready yet, unless Unstop manage page just opened ready
  if (reason !== 'page_ready' && state.lastAttemptAt) {
    const elapsedMs = Date.now() - new Date(state.lastAttemptAt).getTime();
    if (elapsedMs < 10 * 60 * 1000) {
      return { skipped: 'cooldown' };
    }
  }

  return await triggerUnstopExport('daily_window');
}

chrome.runtime.onInstalled.addListener(async () => {
  await ensureAlarm();
  await maybeRunDailySync('startup');
});

chrome.runtime.onStartup.addListener(async () => {
  await ensureAlarm();
  await maybeRunDailySync('startup');
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm && alarm.name === ALARM_NAME) {
    await maybeRunDailySync('alarm');
  }
});

// Parse RFC-4180 CSV line by line safely into {countsMap, totalRows, completeRows, refCodeRows}
function parseUnstopCsvCounts(csvText) {
  const rows = [];
  let row = [];
  let field = '';
  let inQuotes = false;

  const cleanText = String(csvText || '').replace(/^\uFEFF/, '');
  for (let i = 0; i < cleanText.length; i++) {
    const ch = cleanText[i];
    if (inQuotes) {
      if (ch === '"') {
        if (cleanText[i + 1] === '"') {
          field += '"';
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        field += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(field);
      field = '';
    } else if (ch === '\r') {
      continue;
    } else if (ch === '\n') {
      row.push(field);
      rows.push(row);
      row = [];
      field = '';
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field);
    rows.push(row);
  }

  if (rows.length < 2) {
    throw new Error('CSV contains no registration rows.');
  }

  const headers = rows[0].map((h) =>
    String(h || '')
      .replace(/'s/gi, '')
      .replace(/[._\s]+/g, ' ')
      .trim()
      .toLowerCase()
  );

  const statusIdx = headers.findIndex((h) =>
    h === 'reg status' || h === 'registration status' || h === 'status' || h === 'candidate status'
  );
  const refIdx = headers.findIndex((h) =>
    h === 'ref code' || h === 'ref id' || h === 'ref' || h === 'referral code' || h === 'utm campaign'
  );

  if (refIdx === -1) {
    throw new Error('Column "Ref Code" was not found in this Unstop export.');
  }

  const counts = {};
  let totalRows = 0;
  let completeRows = 0;
  let refCodeRows = 0;

  for (let r = 1; r < rows.length; r++) {
    const cols = rows[r];
    if (!cols || cols.length === 0) continue;
    totalRows++;

    const rawStatus = statusIdx >= 0 ? String(cols[statusIdx] || '').trim().toLowerCase() : 'complete';
    if (
      rawStatus.includes('incomplete') ||
      rawStatus.includes('reject') ||
      rawStatus.includes('cancel') ||
      rawStatus.includes('draft') ||
      rawStatus.includes('not registered')
    ) {
      continue;
    }
    completeRows++;

    const rawRef = String(cols[refIdx] || '').trim();
    if (!rawRef || rawRef === '-') continue;
    refCodeRows++;
    counts[rawRef] = (counts[rawRef] || 0) + 1;
  }

  return { counts, totalRows, completeRows, refCodeRows };
}

async function computeQuickFingerprint(csvText) {
  const len = csvText.length;
  const head = csvText.slice(0, 120);
  const tail = csvText.slice(-120);
  return `${len}:${head}:${tail}`;
}

async function pushCountsToDevengers(csvText, capturedVia) {
  const settings = await getSettings();
  const fingerprint = await computeQuickFingerprint(csvText);
  const state = await chrome.storage.local.get(['lastFingerprint', 'lastProcessedAt']);
  const now = Date.now();
  if (state.lastFingerprint === fingerprint && state.lastProcessedAt && now - state.lastProcessedAt < 15000) {
    return { skippedDuplicate: true };
  }

  const parsed = parseUnstopCsvCounts(csvText);
  const baseUrl = String(settings.apiBase || 'https://www.devengers.org').replace(/\/+$/, '');
  const endpoint = `${baseUrl}/api/refer-rank/webhook`;

  const headers = { 'Content-Type': 'application/json' };
  if (settings.webhookSecret && settings.webhookSecret.trim()) {
    headers['X-Webhook-Secret'] = settings.webhookSecret.trim();
  }

  const response = await fetch(endpoint, {
    method: 'POST',
    credentials: 'include',
    headers,
    body: JSON.stringify({
      event: settings.eventSlug || 'hackdevengers-30',
      counts: parsed.counts
    })
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.success) {
    const errMsg = data.error || `HTTP ${response.status} from ${endpoint}`;
    await chrome.storage.local.set({
      lastSyncStatus: 'error',
      lastError: errMsg,
      lastAttemptAt: new Date().toISOString()
    });
    await chrome.action.setBadgeText({ text: '!' });
    await chrome.action.setBadgeBackgroundColor({ color: '#EF4444' });
    return { success: false, error: errMsg };
  }

  await chrome.storage.local.set({
    lastFingerprint: fingerprint,
    lastProcessedAt: now,
    lastSyncedDate: getLocalTodayDateStr(),
    lastSyncStatus: 'success',
    lastError: '',
    lastSyncedAt: new Date().toISOString(),
    lastCapturedVia: capturedVia || 'auto',
    lastTotalRows: parsed.totalRows,
    lastCompleteRows: parsed.completeRows,
    lastRefRows: parsed.refCodeRows,
    lastMatchedParticipants: data.matched || 0,
    lastUniqueCodes: Object.keys(parsed.counts).length
  });
  await chrome.action.setBadgeText({ text: 'DONE' });
  await chrome.action.setBadgeBackgroundColor({ color: '#16A34A' });
  return { success: true, matched: data.matched || 0, ...parsed };
}

async function waitForTabLoad(tabId, timeoutMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return false;
    if (tab.status === 'complete') return true;
    await new Promise((r) => setTimeout(r, 400));
  }
  return false;
}

async function triggerUnstopExport(reason = 'manual') {
  const settings = await getSettings();
  const oppId = String(settings.unstopOppId || '1857389').replace(/[^0-9]/g, '') || '1857389';
  const targetUrl = `https://unstop.com/manage/opportunity/${oppId}/profiles/all-registrations`;

  try {
    let tabs = await chrome.tabs.query({ url: 'https://unstop.com/manage/*' });
    let targetTab =
      tabs.find((t) => (t.url || '').includes(oppId) && (t.url || '').includes('all-registrations')) ||
      tabs.find((t) => (t.url || '').includes(oppId)) ||
      tabs[0];

    if (!targetTab) {
      if (!settings.autoOpenTab) {
        const msg = 'No Unstop Manage tab open. Open All Registrations or enable Auto-open tab.';
        await chrome.storage.local.set({ lastSyncStatus: 'error', lastError: msg, lastAttemptAt: new Date().toISOString() });
        await chrome.action.setBadgeText({ text: '!' });
        await chrome.action.setBadgeBackgroundColor({ color: '#EF4444' });
        return { success: false, error: msg };
      }
      targetTab = await chrome.tabs.create({ url: targetUrl, active: false });
      await waitForTabLoad(targetTab.id, 20000);
      await new Promise((r) => setTimeout(r, 1500));
    } else if (!(targetTab.url || '').includes('all-registrations')) {
      await chrome.tabs.update(targetTab.id, { url: targetUrl });
      await waitForTabLoad(targetTab.id, 20000);
      await new Promise((r) => setTimeout(r, 1500));
    } else if (reason === 'daily_window' || reason === 'manual') {
      await chrome.tabs.reload(targetTab.id);
      await waitForTabLoad(targetTab.id, 20000);
      await new Promise((r) => setTimeout(r, 1500));
    }

    const res = await chrome.tabs.sendMessage(targetTab.id, { action: 'TRIGGER_UNSTOP_DOWNLOAD' }).catch(() => null);
    if (!res || !res.clicked) {
      const msg = (res && res.error) || 'Could not click Download Registrations. Make sure you are signed into Unstop.';
      await chrome.storage.local.set({ lastSyncStatus: 'error', lastError: msg, lastAttemptAt: new Date().toISOString() });
      await chrome.action.setBadgeText({ text: '!' });
      await chrome.action.setBadgeBackgroundColor({ color: '#EF4444' });
      return { success: false, error: msg };
    }
    await chrome.storage.local.set({ lastAttemptAt: new Date().toISOString() });
    return { success: true, clicked: true };
  } catch (err) {
    const msg = err && err.message ? err.message : 'Sync failed';
    await chrome.storage.local.set({ lastSyncStatus: 'error', lastError: msg, lastAttemptAt: new Date().toISOString() });
    return { success: false, error: msg };
  }
}

// Fallback listener: if Unstop delivers the CSV from a signed https:// CDN/API download URL instead of Blob
async function tryFetchDownloadUrl(urlStr, fn = '') {
  try {
    const lowUrl = String(urlStr || '').toLowerCase();
    const lowFn = String(fn || '').toLowerCase();
    if (!lowUrl.startsWith('https://')) return;
    const looksRelevant =
      lowFn.includes('regn_') ||
      lowUrl.includes('regn_') ||
      lowUrl.includes('basicinfo') ||
      (lowUrl.includes('unstop') && (lowUrl.includes('.csv') || lowUrl.includes('registration') || lowUrl.includes('download') || lowUrl.includes('export')));
    if (!looksRelevant) return;
    const resp = await fetch(urlStr, { credentials: 'include' });
    if (!resp.ok) return;
    const text = await resp.text();
    const head = text.slice(0, 400).toLowerCase();
    if (head.includes('registration id') || (head.includes('ref code') && head.includes('reg. status'))) {
      await pushCountsToDevengers(text, 'downloads_url');
    }
  } catch (_) {}
}

chrome.downloads.onCreated.addListener(async (item) => {
  await tryFetchDownloadUrl(item.finalUrl || item.url || '', item.filename || '');
});

chrome.downloads.onChanged.addListener(async (delta) => {
  if (!delta || (!delta.filename && !(delta.state && delta.state.current === 'complete'))) return;
  const [item] = await chrome.downloads.search({ id: delta.id });
  if (item) {
    await tryFetchDownloadUrl(item.finalUrl || item.url || '', item.filename || '');
  }
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message) return false;

  if (message.type === 'PROCESS_UNSTOP_CSV' && message.csvText) {
    (async () => {
      try {
        const result = await pushCountsToDevengers(message.csvText, message.capturedVia || 'bridge');
        sendResponse(result);
      } catch (err) {
        const msg = err && err.message ? err.message : 'Failed to parse CSV';
        await chrome.storage.local.set({ lastSyncStatus: 'error', lastError: msg });
        sendResponse({ success: false, error: msg });
      }
    })();
    return true;
  }

  if (message.type === 'RUN_SYNC_NOW') {
    (async () => {
      const result = await triggerUnstopExport('manual');
      sendResponse(result);
    })();
    return true;
  }

  if (message.type === 'UNSTOP_MANAGE_PAGE_READY') {
    (async () => {
      const result = await maybeRunDailySync('page_ready');
      sendResponse(result);
    })();
    return true;
  }

  if (message.type === 'UPDATE_SETTINGS') {
    (async () => {
      await chrome.storage.local.set(message.settings || {});
      await ensureAlarm();
      await maybeRunDailySync('settings_saved');
      sendResponse({ success: true });
    })();
    return true;
  }

  return false;
});

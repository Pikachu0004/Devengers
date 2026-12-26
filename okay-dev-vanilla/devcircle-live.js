/**
 * DevCircle Real-Time Engine (Firebase Firestore Spark Free Tier — $0/month)
 * - Pre-warmed Firestore connection on page load (zero cold-lag when opening comments!)
 * - Instant 24h live comments (clock-skew safe, deduped against REST replies)
 * - Live presence ("● 3 viewing") & typing indicator ("Kishan is typing…")
 * - Real-time Poll Bar animations as other students vote
 * - Live 24h Developer Pulse (no personal details — 1-line live check-ins + emoji reactions)
 */
(function () {
  'use strict';

  const DAY_MS = 24 * 60 * 60 * 1000;
  const PRESENCE_TTL_MS = 75 * 1000;
  const TYPING_TTL_MS = 4500;

  let db = null;
  let readyPromise = null;
  let sessionId = '';
  try {
    sessionId = sessionStorage.getItem('dvg_live_sid') || ('s_' + Math.random().toString(36).slice(2, 10));
    sessionStorage.setItem('dvg_live_sid', sessionId);
  } catch (_) {
    sessionId = 's_' + Math.random().toString(36).slice(2, 10);
  }

  const desiredComments = new Set();
  const commentUnsubs = new Map();
  const presenceUnsubs = new Map();
  const presenceTimers = new Map();
  const typingTimers = new Map();
  const pollUnsubs = new Map();
  let pulseUnsub = null;

  function safeEsc(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const existing = document.querySelector(`script[src="${src}"]`);
      if (existing) {
        if (existing.dataset.loaded === '1') return resolve();
        existing.addEventListener('load', () => resolve(), { once: true });
        existing.addEventListener('error', reject, { once: true });
        return;
      }
      const s = document.createElement('script');
      s.src = src;
      s.async = true;
      s.onload = () => { s.dataset.loaded = '1'; resolve(); };
      s.onerror = reject;
      document.head.appendChild(s);
    });
  }

  async function ensureFirestore() {
    if (db) return db;
    if (readyPromise) return readyPromise;
    readyPromise = (async () => {
      try {
        await loadScript('https://www.gstatic.com/firebasejs/11.0.2/firebase-app-compat.js');
        await loadScript('https://www.gstatic.com/firebasejs/11.0.2/firebase-firestore-compat.js');
        if (!window.firebase) {
          readyPromise = null;
          return null;
        }
        if (!firebase.apps.length) {
          let cfg = {
            apiKey: 'AIzaSyCF8nhoxIHuAnlT26pdEtWXaAijJAVtP0I',
            authDomain: 'devengersbykishan.firebaseapp.com',
            projectId: 'devengersbykishan',
            storageBucket: 'devengersbykishan.firebasestorage.app',
            messagingSenderId: '301409068754',
            appId: '1:301409068754:web:578c3c129ef88e8c742f0b',
          };
          try {
            const res = await fetch('/api/auth/firebase/config');
            if (res.ok) {
              const d = await res.json();
              if (d && d.config && d.config.apiKey) cfg = Object.assign(cfg, d.config);
            }
          } catch (_) {}
          firebase.initializeApp(cfg);
        }
        db = firebase.firestore();
        return db;
      } catch (_) {
        readyPromise = null;
        return null;
      }
    })();
    return readyPromise;
  }

  function warmup() {
    ensureFirestore().catch(() => {});
  }

  function _getPresenceEl(postId) {
    return document.getElementById(`live-presence-${postId}`);
  }

  function _renderPresence(postId, docs) {
    const el = _getPresenceEl(postId);
    if (!el) return;
    const now = Date.now();
    const active = docs.filter(d => d && Number(d.expiresAt || 0) > now);
    const viewers = Math.max(1, active.length);
    const typers = active
      .filter(d => d.sid !== sessionId && d.typing && Number(d.typingUntil || 0) > now)
      .map(d => d.name || 'Someone');

    let html = `<span class="dc-presence-live inline-flex items-center gap-1 font-bold whitespace-nowrap"><span class="dc-presence-dot w-1.5 h-1.5 rounded-full animate-pulse shrink-0"></span>${viewers} viewing</span>`;
    if (typers.length) {
      const label = typers.length === 1 ? `${safeEsc(typers[0])} is typing…` : `${safeEsc(typers[0])} +${typers.length - 1} typing…`;
      html += ` <span class="dc-presence-typing font-bold animate-pulse">&bull; ${label}</span>`;
    }
    el.innerHTML = html;
  }

  async function _writePresence(postId, user, isTyping) {
    if (document.hidden && !isTyping) return;
    const fs = await ensureFirestore();
    if (!fs || !desiredComments.has(postId)) return;
    const now = Date.now();
    const name = (user && user.name) ? String(user.name).split(/\s+/)[0] : 'Member';
    try {
      await fs.collection('live_presence').doc(postId).collection('users').doc(sessionId).set({
        sid: sessionId,
        name: name.slice(0, 24),
        typing: Boolean(isTyping),
        typingUntil: isTyping ? now + TYPING_TTL_MS : 0,
        expiresAt: now + PRESENCE_TTL_MS,
      });
    } catch (_) {}
  }

  async function watchPostComments(postId, user, onNewLiveReply) {
    if (desiredComments.has(postId) && commentUnsubs.has(postId)) return;
    desiredComments.add(postId);
    const fs = await ensureFirestore();
    if (!fs || !desiredComments.has(postId) || commentUnsubs.has(postId)) return;
    commentUnsubs.set(postId, () => {});

    // Query latest 30 comments with NO client-clock `since` filter (immune to clock skew!)
    try {
      const unsub = fs.collection('live_comments').doc(postId).collection('items')
        .orderBy('createdAt', 'desc')
        .limit(30)
        .onSnapshot((snap) => {
          const now = Date.now();
          snap.docChanges().forEach((ch) => {
            const d = ch.doc.data() || {};
            if (Number(d.expiresAt || 0) <= now) {
              ch.doc.ref.delete().catch(() => {});
              return;
            }
            if (ch.type === 'added' && d.sid !== sessionId) {
              if (typeof onNewLiveReply === 'function') onNewLiveReply(d);
            }
          });
        }, () => {});
      commentUnsubs.set(postId, unsub);
    } catch (_) {}

    _writePresence(postId, user, false);
    const hb = setInterval(() => {
      if (!document.hidden && desiredComments.has(postId)) {
        _writePresence(postId, user, false);
      }
    }, 45000);
    presenceTimers.set(postId, hb);

    try {
      const pUnsub = fs.collection('live_presence').doc(postId).collection('users')
        .limit(50)
        .onSnapshot((snap) => {
          const now = Date.now();
          const items = [];
          snap.forEach((doc) => {
            const d = doc.data() || {};
            if (Number(d.expiresAt || 0) <= now) {
              doc.ref.delete().catch(() => {});
            } else {
              items.push(d);
            }
          });
          _renderPresence(postId, items);
        }, () => {});
      presenceUnsubs.set(postId, pUnsub);
    } catch (_) {}
  }

  function unwatchPostComments(postId) {
    desiredComments.delete(postId);
    if (typingTimers.has(postId)) {
      clearTimeout(typingTimers.get(postId));
      typingTimers.delete(postId);
    }
    if (commentUnsubs.has(postId)) {
      try { commentUnsubs.get(postId)(); } catch (_) {}
      commentUnsubs.delete(postId);
    }
    if (presenceUnsubs.has(postId)) {
      try { presenceUnsubs.get(postId)(); } catch (_) {}
      presenceUnsubs.delete(postId);
    }
    if (presenceTimers.has(postId)) {
      clearInterval(presenceTimers.get(postId));
      presenceTimers.delete(postId);
    }
    if (db) {
      db.collection('live_presence').doc(postId).collection('users').doc(sessionId).delete().catch(() => {});
    }
  }

  function unwatchAllPostComments() {
    Array.from(desiredComments).forEach(unwatchPostComments);
    Array.from(commentUnsubs.keys()).forEach(unwatchPostComments);
    Array.from(presenceUnsubs.keys()).forEach(unwatchPostComments);
  }

  function signalTyping(postId, user) {
    if (!postId || !user || !desiredComments.has(postId)) return;
    if (typingTimers.has(postId)) {
      clearTimeout(typingTimers.get(postId));
    } else {
      _writePresence(postId, user, true);
    }
    typingTimers.set(postId, setTimeout(() => {
      typingTimers.delete(postId);
      if (desiredComments.has(postId)) _writePresence(postId, user, false);
    }, 3200));
  }

  async function publishLiveComment(postId, user, body) {
    const fs = await ensureFirestore();
    if (!fs) return;
    const now = Date.now();
    try {
      await fs.collection('live_comments').doc(postId).collection('items').add({
        sid: sessionId,
        user_id: (user && user.id) ? String(user.id).slice(0, 80) : '',
        author_name: (user && user.name) ? String(user.name).slice(0, 60) : 'Developer',
        body: String(body || '').slice(0, 1200),
        createdAt: now,
        expiresAt: now + DAY_MS,
      });
    } catch (_) {}
  }

  async function publishPollVote(pollId, options, totalVotes) {
    const fs = await ensureFirestore();
    if (!fs) return;
    const nextTotal = Math.max(0, Number(totalVotes || 0));
    const safeOpts = Array.isArray(options) ? options.slice(0, 10) : [];
    const ref = fs.collection('live_polls').doc(String(pollId));
    try {
      await fs.runTransaction(async (tx) => {
        const snap = await tx.get(ref);
        const curTotal = snap.exists ? Number((snap.data() || {}).total_votes || 0) : -1;
        if (nextTotal >= curTotal) {
          tx.set(ref, {
            options: safeOpts,
            total_votes: nextTotal,
            updatedAt: Date.now(),
          });
        }
      });
    } catch (_) {}
  }

  async function watchPolls(pollIds, onPollUpdate) {
    const fs = await ensureFirestore();
    if (!fs || !Array.isArray(pollIds)) return;
    pollIds.forEach((pid) => {
      const id = String(pid || '');
      if (!id || pollUnsubs.has(id)) return;
      pollUnsubs.set(id, () => {});
      try {
        const unsub = fs.collection('live_polls').doc(id).onSnapshot((doc) => {
          if (!doc.exists) return;
          const d = doc.data() || {};
          if (typeof onPollUpdate === 'function' && Array.isArray(d.options)) {
            onPollUpdate(id, d.options, Number(d.total_votes || 0));
          }
        }, () => {});
        pollUnsubs.set(id, unsub);
      } catch (_) {
        pollUnsubs.delete(id);
      }
    });
  }

  function unwatchAllPolls() {
    pollUnsubs.forEach(fn => { try { fn(); } catch (_) {} });
    pollUnsubs.clear();
  }

  // ============ Live 24h Developer Pulse (No Personal Details!) ============
  let desiredPulse = false;
  function unwatchPulse() {
    desiredPulse = false;
    if (pulseUnsub) {
      try { pulseUnsub(); } catch (_) {}
      pulseUnsub = null;
    }
  }

  async function watchPulse(onUpdate) {
    desiredPulse = true;
    const fs = await ensureFirestore();
    if (!desiredPulse) return;
    if (!fs) {
      if (typeof onUpdate === 'function') onUpdate([], false, 'init_failed');
      return;
    }
    if (pulseUnsub) {
      try { pulseUnsub(); } catch (_) {}
      pulseUnsub = null;
    }
    try {
      pulseUnsub = fs.collection('live_pulse')
        .orderBy('createdAt', 'desc')
        .limit(40)
        .onSnapshot((snap) => {
          const now = Date.now();
          const active = [];
          snap.forEach((doc) => {
            const d = doc.data() || {};
            if (Number(d.expiresAt || 0) <= now) {
              doc.ref.delete().catch(() => {});
            } else {
              active.push(Object.assign({ id: doc.id }, d));
            }
          });
          if (typeof onUpdate === 'function') onUpdate(active, true, '');
        }, (err) => {
          if (typeof onUpdate === 'function') onUpdate([], false, (err && err.code) || 'error');
        });
    } catch (err) {
      if (typeof onUpdate === 'function') onUpdate([], false, (err && err.code) || 'error');
    }
  }

  async function postPulse(user, { text, tag }) {
    const fs = await ensureFirestore();
    if (!fs) return { success: false, error: 'Live Pulse not ready yet.' };
    const uid = String((user && user.id) || '').trim();
    if (!uid) return { success: false, error: 'Please sign in first.' };
    const cleanText = String(text || '').trim().slice(0, 160);
    if (cleanText.length < 4) return { success: false, error: 'Write at least a few words.' };
    const now = Date.now();
    try {
      await fs.collection('live_pulse').add({
        text: cleanText,
        tag: String(tag || 'Building').slice(0, 24),
        user_id: uid.slice(0, 80),
        author_name: String((user && user.name) || 'Developer').slice(0, 50),
        reactions: { fire: 0, idea: 0, rocket: 0, clap: 0 },
        createdAt: now,
        expiresAt: now + DAY_MS,
      });
      return { success: true };
    } catch (_) {
      return { success: false, error: 'Publish updated firestore.rules in Firebase Console.' };
    }
  }

  const MAX_PULSE_REACTIONS = 5;
  const PULSE_RX_KEY = 'dvg_pulse_rx_v1';

  function _readPulseRxMap() {
    try {
      const raw = localStorage.getItem(PULSE_RX_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return (parsed && typeof parsed === 'object') ? parsed : {};
    } catch (_) { return {}; }
  }

  function _writePulseRxMap(map) {
    try {
      const keys = Object.keys(map);
      if (keys.length > 200) {
        keys.slice(0, keys.length - 150).forEach((k) => { delete map[k]; });
      }
      localStorage.setItem(PULSE_RX_KEY, JSON.stringify(map));
    } catch (_) {}
  }

  function getPulseReactCount(pulseId, key) {
    const map = _readPulseRxMap();
    return Math.max(0, Number(map[`${pulseId}:${key}`] || 0));
  }

  async function reactPulse(pulseId, key) {
    const allowed = new Set(['fire', 'idea', 'rocket', 'clap']);
    if (!allowed.has(key)) return { success: false };
    const rxKey = `${pulseId}:${key}`;
    const map = _readPulseRxMap();
    const cur = Math.max(0, Number(map[rxKey] || 0));
    if (cur >= MAX_PULSE_REACTIONS) {
      return { success: false, capped: true, count: cur, max: MAX_PULSE_REACTIONS };
    }
    const next = cur + 1;
    map[rxKey] = next;
    _writePulseRxMap(map);

    const fs = await ensureFirestore();
    if (!fs) {
      map[rxKey] = cur;
      _writePulseRxMap(map);
      return { success: false };
    }
    const ref = fs.collection('live_pulse').doc(String(pulseId));
    try {
      await fs.runTransaction(async (tx) => {
        const snap = await tx.get(ref);
        if (!snap.exists) return;
        const d = snap.data() || {};
        if (Number(d.expiresAt || 0) <= Date.now()) return;
        const reactions = Object.assign({ fire: 0, idea: 0, rocket: 0, clap: 0 }, d.reactions || {});
        reactions[key] = Number(reactions[key] || 0) + 1;
        tx.update(ref, { reactions });
      });
      return { success: true, count: next, max: MAX_PULSE_REACTIONS };
    } catch (_) {
      map[rxKey] = cur;
      _writePulseRxMap(map);
      return { success: false };
    }
  }

  async function deletePulse(pulseId) {
    if (!pulseId) return { success: false, error: 'Invalid pulse ID.' };
    const fs = await ensureFirestore();
    if (!fs) return { success: false, error: 'Live Pulse not ready yet.' };
    try {
      await fs.collection('live_pulse').doc(String(pulseId)).delete();
      return { success: true };
    } catch (_) {
      return { success: false, error: 'Publish updated firestore.rules to enable deleting pulses.' };
    }
  }

  window.addEventListener('pagehide', () => {
    unwatchAllPostComments();
    unwatchAllPolls();
    unwatchPulse();
  });

  window.DevCircleLive = {
    warmup,
    watchPostComments,
    unwatchPostComments,
    unwatchAllPostComments,
    signalTyping,
    publishLiveComment,
    watchPolls,
    unwatchAllPolls,
    publishPollVote,
    watchPulse,
    unwatchPulse,
    postPulse,
    reactPulse,
    getPulseReactCount,
    MAX_PULSE_REACTIONS,
    deletePulse,
  };
})();

/**
 * DevCircle Real-Time Engine (Firebase Firestore Spark Free Tier — $0/month)
 * - Ephemeral 24h live comments + replies (instant across all open browsers)
 * - Live presence ("● 3 viewing") & typing indicator ("Kishan is typing…")
 * - Real-time Poll Bar animations as other students vote
 * - Live 24h Auto-Expiring Hackathon Team-Finder Squads (join + leave)
 *
 * Quota-safe: bounded `.limit(50)` listeners, paused heartbeats when tab is hidden,
 * atomic poll transactions, clean unsubscribes, and 24h `expiresAt` pruning.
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
  let squadsUnsub = null;

  function safeEsc(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      if (document.querySelector(`script[src="${src}"]`)) return resolve();
      const s = document.createElement('script');
      s.src = src;
      s.async = true;
      s.onload = resolve;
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
        readyPromise = null; // allow retry on transient network error
        return null;
      }
    })();
    return readyPromise;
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
    if (document.hidden && !isTyping) return; // save Spark free-tier writes when tab is hidden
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
    desiredComments.add(postId);
    const fs = await ensureFirestore();
    // Bail out if user closed drawer while Firestore was loading
    if (!fs || !desiredComments.has(postId) || commentUnsubs.has(postId)) return;

    const since = Date.now();
    try {
      const unsub = fs.collection('live_comments').doc(postId).collection('items')
        .where('createdAt', '>=', since)
        .limit(50)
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
      try {
        const unsub = fs.collection('live_polls').doc(id).onSnapshot((doc) => {
          if (!doc.exists) return;
          const d = doc.data() || {};
          if (typeof onPollUpdate === 'function' && Array.isArray(d.options)) {
            onPollUpdate(id, d.options, Number(d.total_votes || 0));
          }
        }, () => {});
        pollUnsubs.set(id, unsub);
      } catch (_) {}
    });
  }

  function unwatchAllPolls() {
    pollUnsubs.forEach(fn => { try { fn(); } catch (_) {} });
    pollUnsubs.clear();
  }

  // ============ 24h Auto-Expiring Hackathon Team-Finder Squads ============
  function unwatchSquads() {
    if (squadsUnsub) {
      try { squadsUnsub(); } catch (_) {}
      squadsUnsub = null;
    }
  }

  async function watchSquads(onUpdate) {
    const fs = await ensureFirestore();
    if (!fs) {
      if (typeof onUpdate === 'function') onUpdate([], false, 'init_failed');
      return;
    }
    unwatchSquads();
    try {
      squadsUnsub = fs.collection('live_squads')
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

  async function createSquad(user, { pitch, hackathon, maxSize }) {
    const fs = await ensureFirestore();
    if (!fs) return { success: false, error: 'Live Squads not ready yet.' };
    const uid = String((user && user.id) || '').trim();
    if (!uid) return { success: false, error: 'Please sign in again to post a squad.' };
    const cleanPitch = String(pitch || '').trim().slice(0, 220);
    if (cleanPitch.length < 6) return { success: false, error: 'Write at least a short 1-line pitch.' };
    const maxN = Math.min(6, Math.max(2, parseInt(maxSize || 4, 10) || 4));
    const now = Date.now();
    const uname = String((user && user.name) || 'Developer').slice(0, 50);
    try {
      await fs.collection('live_squads').add({
        pitch: cleanPitch,
        hackathon: String(hackathon || '').trim().slice(0, 80),
        host_id: uid.slice(0, 80),
        host_name: uname,
        max_size: maxN,
        members: [{ id: uid.slice(0, 80), name: uname }],
        createdAt: now,
        expiresAt: now + DAY_MS,
      });
      return { success: true };
    } catch (e) {
      return { success: false, error: 'Publish firestore.rules in Firebase Console to enable Squads.' };
    }
  }

  async function joinSquad(squadId, user) {
    const fs = await ensureFirestore();
    if (!fs || !user) return { success: false, error: 'Sign in to join a squad.' };
    const uid = String(user.id || '').trim();
    if (!uid) return { success: false, error: 'Please sign in again to join.' };
    const uname = String(user.name || 'Developer').slice(0, 50);
    const ref = fs.collection('live_squads').doc(String(squadId));
    try {
      return await fs.runTransaction(async (tx) => {
        const snap = await tx.get(ref);
        if (!snap.exists) return { success: false, error: 'Squad expired.' };
        const d = snap.data() || {};
        if (Number(d.expiresAt || 0) <= Date.now()) return { success: false, error: 'Squad expired.' };
        const members = Array.isArray(d.members) ? d.members.slice() : [];
        if (members.some(m => String(m.id || '') === uid)) return { success: true, already: true };
        if (members.length >= Number(d.max_size || 4)) return { success: false, error: 'Squad is already full!' };
        members.push({ id: uid.slice(0, 80), name: uname });
        tx.update(ref, { members });
        return { success: true };
      });
    } catch (_) {
      return { success: false, error: 'Could not join right now.' };
    }
  }

  async function leaveSquad(squadId, user) {
    const fs = await ensureFirestore();
    if (!fs || !user) return { success: false, error: 'Sign in first.' };
    const uid = String(user.id || '').trim();
    if (!uid) return { success: false, error: 'Missing user ID.' };
    const ref = fs.collection('live_squads').doc(String(squadId));
    try {
      return await fs.runTransaction(async (tx) => {
        const snap = await tx.get(ref);
        if (!snap.exists) return { success: false, error: 'Squad expired.' };
        const d = snap.data() || {};
        if (String(d.host_id || '') === uid) return { success: false, error: 'Host stays in the squad until it auto-expires.' };
        const members = Array.isArray(d.members) ? d.members.slice() : [];
        const next = members.filter(m => String(m.id || '') !== uid);
        if (next.length === members.length) return { success: true };
        tx.update(ref, { members: next });
        return { success: true };
      });
    } catch (_) {
      return { success: false, error: 'Could not leave right now.' };
    }
  }

  window.addEventListener('pagehide', () => {
    unwatchAllPostComments();
    unwatchAllPolls();
    unwatchSquads();
  });

  window.DevCircleLive = {
    watchPostComments,
    unwatchPostComments,
    unwatchAllPostComments,
    signalTyping,
    publishLiveComment,
    watchPolls,
    unwatchAllPolls,
    publishPollVote,
    watchSquads,
    unwatchSquads,
    createSquad,
    joinSquad,
    leaveSquad,
  };
})();

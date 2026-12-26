/**
 * DevCircle Real-Time Engine (Firebase Firestore Spark Free Tier — $0/month)
 * - Ephemeral 24h live comments + replies (instant across all open browsers)
 * - Live presence ("● 3 viewing") & typing indicator ("Kishan is typing…")
 * - Real-time Poll Bar animations as other students vote
 * - Live 24h Auto-Expiring Hackathon Team-Finder Squads
 *
 * Every ephemeral signal carries `expiresAt` and auto-prunes expired docs
 * client-side so Firestore storage stays near zero forever.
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
        if (!window.firebase) return null;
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

    let html = `<span class="inline-flex items-center gap-1 text-emerald-500 font-bold"><span class="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse"></span>${viewers} viewing</span>`;
    if (typers.length) {
      const label = typers.length === 1 ? `${safeEsc(typers[0])} is typing…` : `${safeEsc(typers[0])} +${typers.length - 1} typing…`;
      html += ` <span class="text-[#7B42F6] font-bold animate-pulse">&bull; ${label}</span>`;
    }
    el.innerHTML = html;
  }

  async function _writePresence(postId, user, isTyping) {
    const fs = await ensureFirestore();
    if (!fs) return;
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
    const fs = await ensureFirestore();
    if (!fs || commentUnsubs.has(postId)) return;

    // 1. Live ephemeral comments (only last 24h)
    const since = Date.now();
    try {
      const unsub = fs.collection('live_comments').doc(postId).collection('items')
        .where('createdAt', '>=', since - 5000)
        .onSnapshot((snap) => {
          snap.docChanges().forEach((ch) => {
            if (ch.type === 'added') {
              const d = ch.doc.data() || {};
              if (d.sid === sessionId) return; // already rendered optimistically
              if (typeof onNewLiveReply === 'function') onNewLiveReply(d);
            }
            const raw = ch.doc.data() || {};
            if (raw.expiresAt && Number(raw.expiresAt) < Date.now()) {
              ch.doc.ref.delete().catch(() => {});
            }
          });
        }, () => {});
      commentUnsubs.set(postId, unsub);
    } catch (_) {}

    // 2. Live presence ("● X viewing" & "Kishan is typing…")
    _writePresence(postId, user, false);
    const hb = setInterval(() => _writePresence(postId, user, false), 45000);
    presenceTimers.set(postId, hb);
    try {
      const pUnsub = fs.collection('live_presence').doc(postId).collection('users')
        .onSnapshot((snap) => {
          const items = [];
          snap.forEach((doc) => {
            const d = doc.data() || {};
            if (Number(d.expiresAt || 0) < Date.now()) {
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

  function signalTyping(postId, user) {
    if (!postId || !user) return;
    if (typingTimers.has(postId)) {
      clearTimeout(typingTimers.get(postId));
    } else {
      _writePresence(postId, user, true);
    }
    typingTimers.set(postId, setTimeout(() => {
      typingTimers.delete(postId);
      _writePresence(postId, user, false);
    }, 3200));
  }

  async function publishLiveComment(postId, user, body) {
    const fs = await ensureFirestore();
    if (!fs) return;
    const now = Date.now();
    try {
      await fs.collection('live_comments').doc(postId).collection('items').add({
        sid: sessionId,
        user_id: (user && user.id) ? String(user.id) : '',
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
    try {
      await fs.collection('live_polls').doc(String(pollId)).set({
        options: Array.isArray(options) ? options : [],
        total_votes: Number(totalVotes || 0),
        updatedAt: Date.now(),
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
  async function watchSquads(onUpdate) {
    const fs = await ensureFirestore();
    if (!fs) {
      if (typeof onUpdate === 'function') onUpdate([], false);
      return;
    }
    if (squadsUnsub) {
      try { squadsUnsub(); } catch (_) {}
      squadsUnsub = null;
    }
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
              // Auto-delete expired 24h squad so free tier stays clean forever
              doc.ref.delete().catch(() => {});
            } else {
              active.push(Object.assign({ id: doc.id }, d));
            }
          });
          if (typeof onUpdate === 'function') onUpdate(active, true);
        }, () => {
          if (typeof onUpdate === 'function') onUpdate([], false);
        });
    } catch (_) {
      if (typeof onUpdate === 'function') onUpdate([], false);
    }
  }

  async function createSquad(user, { pitch, hackathon, maxSize }) {
    const fs = await ensureFirestore();
    if (!fs) return { success: false, error: 'Live Squads not ready yet.' };
    const cleanPitch = String(pitch || '').trim().slice(0, 220);
    if (cleanPitch.length < 6) return { success: false, error: 'Write at least a short 1-line pitch.' };
    const maxN = Math.min(6, Math.max(2, parseInt(maxSize || 4, 10) || 4));
    const now = Date.now();
    const uid = String((user && user.id) || '');
    const uname = String((user && user.name) || 'Developer').slice(0, 50);
    try {
      await fs.collection('live_squads').add({
        pitch: cleanPitch,
        hackathon: String(hackathon || '').trim().slice(0, 80),
        host_id: uid,
        host_name: uname,
        max_size: maxN,
        members: [{ id: uid, name: uname }],
        createdAt: now,
        expiresAt: now + DAY_MS, // strict 24h auto-expire!
      });
      return { success: true };
    } catch (e) {
      return { success: false, error: 'Enable Firestore rules in Firebase Console to post squads.' };
    }
  }

  async function joinSquad(squadId, user) {
    const fs = await ensureFirestore();
    if (!fs || !user) return { success: false, error: 'Sign in to join a squad.' };
    const uid = String(user.id || '');
    const uname = String(user.name || 'Developer').slice(0, 50);
    const ref = fs.collection('live_squads').doc(String(squadId));
    try {
      const res = await fs.runTransaction(async (tx) => {
        const snap = await tx.get(ref);
        if (!snap.exists) return { success: false, error: 'Squad expired.' };
        const d = snap.data() || {};
        const members = Array.isArray(d.members) ? d.members.slice() : [];
        if (members.some(m => String(m.id) === uid)) return { success: true, already: true };
        if (members.length >= Number(d.max_size || 4)) return { success: false, error: 'Squad is already full!' };
        members.push({ id: uid, name: uname });
        tx.update(ref, { members });
        return { success: true };
      });
      return res;
    } catch (_) {
      return { success: false, error: 'Could not join right now.' };
    }
  }

  window.addEventListener('pagehide', () => {
    Array.from(presenceUnsubs.keys()).forEach(unwatchPostComments);
    unwatchAllPolls();
    if (squadsUnsub) { try { squadsUnsub(); } catch (_) {} }
  });

  window.DevCircleLive = {
    watchPostComments,
    unwatchPostComments,
    signalTyping,
    publishLiveComment,
    watchPolls,
    unwatchAllPolls,
    publishPollVote,
    watchSquads,
    createSquad,
    joinSquad,
  };
})();

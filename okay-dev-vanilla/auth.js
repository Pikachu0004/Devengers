/**
 * Devengers Global Authentication & Notification Helper.
 * Handles session checking, navbar updates with real avatar photos, 2FA OTP,
 * role-based security lockdown, and real-time community notifications across all pages.
 */

window.DevengersTrack = function trackDevengersEvent(eventName, params = {}) {
    try {
        if (!eventName) return;
        const cleanParams = Object.assign({
            page_path: window.location.pathname,
            transport_type: 'beacon'
        }, params || {});
        if (typeof window.gtag === 'function') {
            window.gtag('event', eventName, cleanParams);
        } else if (Array.isArray(window.dataLayer)) {
            window.dataLayer.push(Object.assign({ event: eventName }, cleanParams));
        }
    } catch (_) {}
};

(function applyPrePaintAuthHint() {
    try {
        const hasSession = Boolean(
            localStorage.getItem('devengers_user_session') ||
            localStorage.getItem('devengers_avatar_cache') ||
            localStorage.getItem('devengers_nav_avatar_thumb') ||
            localStorage.getItem('devengers_token')
        );
        if (hasSession) {
            document.documentElement.classList.add('devengers-logged-in');
            let cssRules = [
                'html.devengers-logged-in nav a[href="register.html"], html.devengers-logged-in nav a[href="/register"], html.devengers-logged-in footer a[href="register.html"], html.devengers-logged-in footer a[href="/register"], html.devengers-logged-in .devengers-navbar-notch a[href="register.html"], html.devengers-logged-in .devengers-navbar-notch a[href="/register"] { display: none !important; }',
                'html.devengers-logged-in .nav-profile-inner > svg { display: none !important; }'
            ];
            let thumbUrl = '';
            try {
                const thumbRaw = JSON.parse(localStorage.getItem('devengers_nav_avatar_thumb') || 'null');
                if (thumbRaw && typeof thumbRaw.dataUrl === 'string' && thumbRaw.dataUrl.startsWith('data:image/')) {
                    thumbUrl = thumbRaw.dataUrl;
                }
            } catch (_) {}
            if (!thumbUrl) {
                try {
                    const avRaw = JSON.parse(localStorage.getItem('devengers_avatar_cache') || 'null');
                    const sessRaw = JSON.parse(localStorage.getItem('devengers_user_session') || 'null');
                    const sessUser = sessRaw && (sessRaw.user || sessRaw);
                    const cand = (avRaw && (avRaw.avatar_url || avRaw.url)) || (sessUser && sessUser.avatar_url) || '';
                    if (cand && (cand.startsWith('data:image/') || cand.startsWith('/') || cand.startsWith('http'))) {
                        thumbUrl = (cand.startsWith('http') || cand.startsWith('/') || cand.startsWith('data:')) ? cand : '/' + cand;
                    }
                } catch (_) {}
            }
            if (thumbUrl && !/["\\()\n\r]/.test(thumbUrl)) {
                cssRules.push(`html.devengers-logged-in .nav-profile-inner { background-image: url("${thumbUrl}") !important; background-size: cover !important; background-position: center !important; }`);
            }
            const st = document.createElement('style');
            st.id = 'devengers-auth-prepaint';
            st.textContent = cssRules.join('\n');
            (document.head || document.documentElement).appendChild(st);
        }
    } catch (_) {}
})();

(function installPublicApiSwrFetch() {
    if (typeof window === 'undefined' || typeof window.fetch !== 'function' || window.__devengersSwrFetchInstalled) return;
    window.__devengersSwrFetchInstalled = true;

    const rawFetch = window.fetch.bind(window);
    window.__devengersRawFetch = rawFetch;

    const SWR_PREFIX = 'devengers_api_swr_v2:';
    try {
        for (let i = localStorage.length - 1; i >= 0; i--) {
            const lk = localStorage.key(i);
            if (lk && lk.startsWith('devengers_api_swr:')) localStorage.removeItem(lk);
        }
    } catch (_) {}
    const PUBLIC_SWR_SET = new Set([
        '/api/events',
        '/api/events/featured',
        '/api/courses',
        '/api/courses/sync-info',
        '/api/pyqs',
        '/api/dsa/sheet',
        '/api/dsa/potd',
        '/api/gallery/posters',
        '/api/gallery/previous-events',
        '/api/gallery/sync-info',
        '/api/community/projects',
        '/api/certificates/competitions',
        '/api/refer-rank/events',
        '/api/refer-rank/leaderboard'
    ]);
    const memoryCache = new Map();
    const inflightReval = new Map();
    const MAX_ENTRY_CHARS = 1200000;
    const HARD_TTL_MS = 2 * 60 * 60 * 1000; // 2 hours stale fallback window
    const REVALIDATE_AFTER_MS = 300000;     // 5 minutes: avoids re-hitting Render on back/page switches

    function pruneSwrStorage(minFreeEntries = 3) {
        try {
            const keys = [];
            for (let i = 0; i < localStorage.length; i++) {
                const k = localStorage.key(i);
                if (k && k.startsWith(SWR_PREFIX)) {
                    let ts = 0;
                    try { ts = JSON.parse(localStorage.getItem(k) || '{}').ts || 0; } catch (_) {}
                    keys.push({ k, ts });
                }
            }
            keys.sort((a, b) => a.ts - b.ts);
            for (let i = 0; i < Math.min(minFreeEntries, keys.length); i++) {
                localStorage.removeItem(keys[i].k);
            }
        } catch (_) {}
    }

    function readSwr(cacheKey) {
        const mem = memoryCache.get(cacheKey);
        if (mem && (Date.now() - mem.ts) < HARD_TTL_MS) return mem;
        try {
            const raw = localStorage.getItem(SWR_PREFIX + cacheKey);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!parsed || typeof parsed.text !== 'string' || (Date.now() - (parsed.ts || 0)) >= HARD_TTL_MS) {
                localStorage.removeItem(SWR_PREFIX + cacheKey);
                return null;
            }
            memoryCache.set(cacheKey, parsed);
            return parsed;
        } catch (_) {
            return null;
        }
    }

    function writeSwr(cacheKey, text) {
        if (!text || text.length < 2) return;
        const entry = { ts: Date.now(), text };
        memoryCache.set(cacheKey, entry);
        if (text.length > MAX_ENTRY_CHARS) return;
        const payload = JSON.stringify(entry);
        try {
            localStorage.setItem(SWR_PREFIX + cacheKey, payload);
        } catch (_) {
            pruneSwrStorage(4);
            try { localStorage.setItem(SWR_PREFIX + cacheKey, payload); } catch (_) {}
        }
    }

    async function fetchWithRetry(input, init, maxAttempts = 2) {
        let lastErr = null;
        for (let attempt = 1; attempt <= maxAttempts; attempt++) {
            try {
                const resp = await rawFetch(input, init);
                if (resp.status >= 502 && resp.status <= 504 && attempt < maxAttempts) {
                    await new Promise(r => setTimeout(r, 700));
                    continue;
                }
                return resp;
            } catch (err) {
                lastErr = err;
                if (err && err.name === 'AbortError') throw err;
                if (attempt < maxAttempts) {
                    await new Promise(r => setTimeout(r, 700));
                }
            }
        }
        throw lastErr;
    }

    function revalidateInBackground(cacheKey, input, init, prevText) {
        if (inflightReval.has(cacheKey)) return;
        const p = fetchWithRetry(input, init, 2)
            .then(async resp => {
                if (!resp || !resp.ok) return;
                const text = await resp.text();
                try {
                    const obj = JSON.parse(text);
                    if (obj && obj.success !== false) {
                        writeSwr(cacheKey, text);
                        if (text !== prevText) {
                            window.dispatchEvent(new CustomEvent('devengers:api-revalidated', {
                                detail: { cacheKey, data: obj }
                            }));
                        }
                    }
                } catch (_) {}
            })
            .catch(() => {})
            .finally(() => { inflightReval.delete(cacheKey); });
        inflightReval.set(cacheKey, p);
    }

    window.fetch = async function(input, init) {
        const method = ((init && init.method) || (typeof Request !== 'undefined' && input instanceof Request ? input.method : 'GET')).toUpperCase();
        if (method !== 'GET') {
            let finalInit = init;
            try {
                const rawUrl = typeof input === 'string' ? input : (input && input.url) || '';
                const u = new URL(rawUrl, window.location.origin);
                if (u.origin === window.location.origin && (u.pathname.startsWith('/api/admin/') || u.pathname.startsWith('/api/user/') || u.pathname === '/api/auth/change-password')) {
                    const tk = localStorage.getItem('devengers_token');
                    if (tk) {
                        const h = new Headers((init && init.headers) || {});
                        if (!h.has('Authorization')) h.set('Authorization', `Bearer ${tk}`);
                        finalInit = Object.assign({}, init || {}, { headers: h });
                    }
                }
            } catch (_) {}
            // Invalidate public client SWR cache after successful write operations
            return rawFetch(input, finalInit).then(resp => {
                if (resp && resp.ok && typeof input === 'string' && !input.includes('/api/auth/') && !input.includes('/api/notifications/') && !input.includes('/api/user/dsa-progress')) {
                    memoryCache.clear();
                    pruneSwrStorage(50);
                }
                return resp;
            });
        }

        let urlObj;
        try {
            const rawUrl = typeof input === 'string' ? input : (input && input.url) || '';
            urlObj = new URL(rawUrl, window.location.origin);
        } catch (_) {
            return rawFetch(input, init);
        }

        if (urlObj.origin !== window.location.origin) {
            return rawFetch(input, init);
        }
        if (urlObj.pathname.startsWith('/api/admin/') || urlObj.pathname.startsWith('/api/user/')) {
            const tk = localStorage.getItem('devengers_token');
            if (tk) {
                const h = new Headers((init && init.headers) || {});
                if (!h.has('Authorization')) h.set('Authorization', `Bearer ${tk}`);
                return rawFetch(input, Object.assign({}, init || {}, { headers: h }));
            }
            return rawFetch(input, init);
        }
        if (!PUBLIC_SWR_SET.has(urlObj.pathname)) {
            return rawFetch(input, init);
        }
        if (urlObj.searchParams.has('fresh') || urlObj.searchParams.has('nocache')) {
            return fetchWithRetry(input, init, 2);
        }

        const cacheKey = urlObj.pathname + urlObj.search;
        const cached = readSwr(cacheKey);
        if (cached) {
            if ((Date.now() - cached.ts) > REVALIDATE_AFTER_MS) {
                revalidateInBackground(cacheKey, input, init, cached.text);
            }
            return new Response(cached.text, {
                status: 200,
                headers: { 'Content-Type': 'application/json; charset=utf-8', 'X-Client-SWR': 'HIT' }
            });
        }

        const resp = await fetchWithRetry(input, init, 2);
        if (resp && resp.ok) {
            try {
                const clone = resp.clone();
                const text = await clone.text();
                const parsed = JSON.parse(text);
                if (parsed && parsed.success !== false) {
                    writeSwr(cacheKey, text);
                }
            } catch (_) {}
        }
        return resp;
    };
})();

window.DevengersAuth = {
    currentUser: null,
    escape(str) {
        return String(str || '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    },
    DEFAULT_AVATAR: '/Assets/avatars/default-guest.webp',
    _unwrapUser(u) {
        return (u && typeof u === 'object') ? (u.user || u) : null;
    },
    _normalizeAvatarUrl(raw) {
        const clean = String(raw || '').trim();
        if (!clean || clean === 'null' || clean === 'undefined' || /["'<>]/.test(clean)) return '';
        if (clean.startsWith('data:image/') || clean.startsWith('http://') || clean.startsWith('https://') || clean.startsWith('/')) {
            return clean;
        }
        // Only allow real relative asset paths — never render raw storage keys/filenames as broken text
        if (/\.(webp|png|jpe?g|gif|svg)(\?.*)?$/i.test(clean) && clean.includes('/')) {
            return '/' + clean.replace(/^\.?\//, '');
        }
        return '';
    },
    _resolveBestAvatarUrl(user) {
        const u = this._unwrapUser(user);
        let raw = u ? this._normalizeAvatarUrl(u.avatar_url) : '';
        if (!raw) {
            try {
                const av = JSON.parse(localStorage.getItem('devengers_avatar_cache') || 'null');
                if (av) raw = this._normalizeAvatarUrl(av.avatar_url || av.url);
            } catch (_) {}
        }
        if (!raw) {
            try {
                const sess = this._unwrapUser(JSON.parse(localStorage.getItem('devengers_user_session') || 'null'));
                if (sess) raw = this._normalizeAvatarUrl(sess.avatar_url);
            } catch (_) {}
        }
        if (!raw) {
            try {
                const th = JSON.parse(localStorage.getItem('devengers_nav_avatar_thumb') || 'null');
                if (th && typeof th.dataUrl === 'string' && th.dataUrl.startsWith('data:image/')) {
                    return th.dataUrl;
                }
                if (th && th.src) raw = this._normalizeAvatarUrl(th.src);
            } catch (_) {}
        }
        return raw || this.DEFAULT_AVATAR;
    },

    _saveThumbCache(srcUrl, dataUrl) {
        try {
            if (!srcUrl || !dataUrl || !dataUrl.startsWith('data:image/')) return;
            localStorage.setItem('devengers_nav_avatar_thumb', JSON.stringify({ src: srcUrl, dataUrl }));
            const st = document.getElementById('devengers-auth-prepaint');
            if (st && !st.textContent.includes('background-image') && !/["\\()\n\r]/.test(dataUrl)) {
                st.textContent += `\nhtml.devengers-logged-in .nav-profile-inner { background-image: url("${dataUrl}") !important; background-size: cover !important; background-position: center !important; }`;
            }
        } catch (_) {}
    },

    getCachedAvatarThumb(rawUrl) {
        try {
            const raw = JSON.parse(localStorage.getItem('devengers_nav_avatar_thumb') || 'null');
            if (!raw || typeof raw.dataUrl !== 'string' || !raw.dataUrl.startsWith('data:image/')) return '';
            if (!rawUrl || raw.src === rawUrl) return raw.dataUrl;
            return '';
        } catch (_) {
            return '';
        }
    },

    cacheNavbarAvatarThumbnail(rawUrl) {
        const clean = (rawUrl || '').trim();
        if (!clean) {
            try { localStorage.removeItem('devengers_nav_avatar_thumb'); } catch (_) {}
            return;
        }
        const resolved = (clean.startsWith('http') || clean.startsWith('/') || clean.startsWith('data:')) ? clean : '/' + clean;
        if (clean.startsWith('data:image/') && clean.length < 18000) {
            this._saveThumbCache(clean, clean);
            return;
        }
        const existing = this.getCachedAvatarThumb(clean);
        if (existing) return;

        try {
            const probe = new Image();
            if (!resolved.startsWith('data:') && !resolved.startsWith('/')) {
                probe.crossOrigin = 'anonymous';
            }
            probe.onload = () => {
                try {
                    const size = 96;
                    const canvas = document.createElement('canvas');
                    canvas.width = size;
                    canvas.height = size;
                    const ctx = canvas.getContext('2d');
                    if (!ctx) return;
                    const minSide = Math.min(probe.naturalWidth || size, probe.naturalHeight || size);
                    const sx = ((probe.naturalWidth || size) - minSide) / 2;
                    const sy = ((probe.naturalHeight || size) - minSide) / 2;
                    ctx.drawImage(probe, sx, sy, minSide, minSide, 0, 0, size, size);
                    const dataUrl = canvas.toDataURL('image/jpeg', 0.85);
                    if (dataUrl && dataUrl.startsWith('data:image/')) {
                        this._saveThumbCache(clean, dataUrl);
                    }
                } catch (_) {}
            };
            probe.src = resolved;
        } catch (_) {}
    },

    applyFastCachedState() {
        try {
            const cached = localStorage.getItem('devengers_user_session');
            if (cached) {
                const user = this._unwrapUser(JSON.parse(cached));
                if (user && (user.id || user.email)) {
                    document.documentElement.classList.add('devengers-logged-in');
                    const bestAv = this._resolveBestAvatarUrl(user);
                    if (bestAv && bestAv !== this.DEFAULT_AVATAR && !user.avatar_url) {
                        user.avatar_url = bestAv;
                    }
                    this.currentUser = user;
                    this.applyRoleRestrictions(user);
                    this.updateNavbar(user);
                    return;
                }
            }
            const avOnly = localStorage.getItem('devengers_avatar_cache');
            if (avOnly) {
                const avUser = JSON.parse(avOnly);
                if (avUser && avUser.email) {
                    document.documentElement.classList.add('devengers-logged-in');
                    this.currentUser = avUser;
                    this.updateNavbar(avUser);
                    return;
                }
            }
            const tok = localStorage.getItem('devengers_token');
            if (tok) {
                document.documentElement.classList.add('devengers-logged-in');
                const thumbRaw = JSON.parse(localStorage.getItem('devengers_nav_avatar_thumb') || 'null');
                const tokenHintUser = { email: 'member@devengers.org', name: 'Member', avatar_url: (thumbRaw && thumbRaw.src) || '' };
                this.currentUser = tokenHintUser;
                this.updateNavbar(tokenHintUser);
                return;
            }
        } catch (e) {}
        document.documentElement.classList.remove('devengers-logged-in');
        this.updateNavbar(null);
    },

    async getUser(forceRefresh = false) {
        if (!forceRefresh && this.currentUser) return this.currentUser;
        return this.checkSession(forceRefresh);
    },

    async checkSession(forceRefresh = false) {
        if (!forceRefresh && this._checkSessionPromise) {
            return this._checkSessionPromise;
        }
        if (!forceRefresh && this._lastAuthCheckTs && (Date.now() - this._lastAuthCheckTs) < 3000) {
            return this.currentUser || null;
        }
        const run = this._runCheckSession(forceRefresh);
        this._checkSessionPromise = run;
        try {
            return await run;
        } finally {
            this._lastAuthCheckTs = Date.now();
            if (this._checkSessionPromise === run) {
                this._checkSessionPromise = null;
            }
        }
    },

    async _runCheckSession(forceRefresh = false) {
        try {
            const token = localStorage.getItem('devengers_token') || '';
            const now = Date.now();
            if (!forceRefresh && token && this.currentUser) {
                try {
                    const lastTok = sessionStorage.getItem('devengers_auth_verified_tok');
                    const lastTs = Number(sessionStorage.getItem('devengers_auth_verified_ts') || 0);
                    if (lastTok === token && lastTs && (now - lastTs) < 45000) {
                        if (window.DevengersNotifications) {
                            window.DevengersNotifications.fetchNotifications();
                        }
                        return this.currentUser;
                    }
                } catch (_) {}
            }

            const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
            const timer = controller ? setTimeout(() => controller.abort(), 9000) : null;
            const headers = token ? { 'Authorization': `Bearer ${token}` } : {};
            let res;
            try {
                res = await fetch('/api/auth/me', {
                    headers,
                    signal: controller ? controller.signal : undefined
                });
            } finally {
                if (timer) clearTimeout(timer);
            }

            if (res.ok) {
                const data = await res.json();
                if (data.authenticated && data.user) {
                    this.currentUser = data.user;
                    document.documentElement.classList.add('devengers-logged-in');
                    const activeToken = data.token || token;
                    if (data.token && !localStorage.getItem('devengers_token')) {
                        try { localStorage.setItem('devengers_token', data.token); } catch(e) {}
                    }
                    try {
                        const prevSession = JSON.parse(localStorage.getItem('devengers_user_session') || 'null');
                        if (!data.user.avatar_url && prevSession && prevSession.email === data.user.email && prevSession.avatar_url) {
                            data.user.avatar_url = prevSession.avatar_url;
                        }
                        localStorage.setItem('devengers_user_session', JSON.stringify(data.user));
                        localStorage.setItem('devengers_avatar_cache', JSON.stringify({
                            id: data.user.id || '',
                            email: data.user.email || '',
                            name: data.user.name || '',
                            avatar_url: (data.user.avatar_url && data.user.avatar_url.length < 48000) ? data.user.avatar_url : ''
                        }));
                        this.cacheNavbarAvatarThumbnail(data.user.avatar_url || '');
                        if (activeToken) {
                            sessionStorage.setItem('devengers_auth_verified_tok', activeToken);
                            sessionStorage.setItem('devengers_auth_verified_ts', String(Date.now()));
                        }
                    } catch(e) {
                        try {
                            const slimUser = {
                                id: data.user.id || '',
                                email: data.user.email || '',
                                name: data.user.name || '',
                                role: data.user.role || 'member',
                                avatar_url: (data.user.avatar_url && data.user.avatar_url.length < 48000) ? data.user.avatar_url : ''
                            };
                            localStorage.setItem('devengers_user_session', JSON.stringify(slimUser));
                            localStorage.setItem('devengers_avatar_cache', JSON.stringify(slimUser));
                            this.cacheNavbarAvatarThumbnail(data.user.avatar_url || '');
                        } catch(_) {}
                    }
                    this.applyRoleRestrictions(data.user);
                    this.updateNavbar(data.user);
                    if (window.DevengersNotifications) {
                        window.DevengersNotifications.fetchNotifications();
                    }
                    return data.user;
                } else {
                    this.currentUser = null;
                    document.documentElement.classList.remove('devengers-logged-in');
                    try {
                        localStorage.removeItem('devengers_user_session');
                        localStorage.removeItem('devengers_avatar_cache');
                        localStorage.removeItem('devengers_nav_avatar_thumb');
                        localStorage.removeItem('devengers_token');
                        localStorage.removeItem('devengers_rr_cache');
                        sessionStorage.removeItem('devengers_auth_verified_tok');
                        sessionStorage.removeItem('devengers_auth_verified_ts');
                    } catch (e) {}
                    this.applyRoleRestrictions(null);
                    this.updateNavbar(null);
                    if (window.DevengersNotifications) {
                        window.DevengersNotifications.fetchNotifications();
                    }
                    return null;
                }
            }
            if (res && res.status === 401) {
                this.currentUser = null;
                document.documentElement.classList.remove('devengers-logged-in');
                try {
                    localStorage.removeItem('devengers_user_session');
                    localStorage.removeItem('devengers_avatar_cache');
                    localStorage.removeItem('devengers_nav_avatar_thumb');
                    localStorage.removeItem('devengers_token');
                    localStorage.removeItem('devengers_rr_cache');
                    sessionStorage.removeItem('devengers_auth_verified_tok');
                    sessionStorage.removeItem('devengers_auth_verified_ts');
                } catch(e) {}
                this.applyRoleRestrictions(null);
                this.updateNavbar(null);
                if (window.DevengersNotifications) {
                    window.DevengersNotifications.fetchNotifications();
                }
            }
        } catch (e) {
            console.warn('[DevengersAuth] Session check deferred:', e);
            if (window.DevengersNotifications) {
                window.DevengersNotifications.fetchNotifications();
            }
        }
        return this.currentUser;
    },

    /**
     * Strictly hides or removes all admin sections, admin studio links, and delete controls
     * for users who are NOT authenticated as an administrator.
     */
    applyRoleRestrictions(user) {
        const isAdmin = user && user.role === 'admin';

        if (document.body) {
            if (isAdmin) {
                document.body.classList.add('is-admin');
            } else {
                document.body.classList.remove('is-admin');
            }
        }

        // 1. Target all admin link elements and sections
        const adminElements = document.querySelectorAll(
            'a[href^="admin-"], a[href*="/admin-"], .admin-only, [data-admin-only], #admin-nav-item, #admin-studio-link, .admin-section, #admin-portal-link'
        );
        adminElements.forEach(el => {
            if (isAdmin) {
                el.classList.remove('hidden');
                el.style.display = '';
            } else {
                el.classList.add('hidden');
                el.style.display = 'none';
            }
        });

        // 2. Target delete options across the site - strictly hidden from members
        const deleteControls = document.querySelectorAll(
            '[data-admin-delete], .admin-delete-btn, .btn-admin-delete, #pv-delete-btn, #modal-delete-proj-btn, .delete-btn, button[data-action="delete"]'
        );
        deleteControls.forEach(el => {
            if (isAdmin) {
                el.classList.remove('hidden');
                el.style.display = '';
            } else {
                el.classList.add('hidden');
                el.style.display = 'none';
            }
        });

        // 3. Guard against unauthorized page visits on admin pages
        const currentPage = window.location.pathname.split('/').pop();
        const isProtectedAdminPage = currentPage.startsWith('admin-') || Boolean(document.querySelector('meta[name="devengers-admin-guard"]'));
        if (isProtectedAdminPage) {
            if (!isAdmin) {
                console.warn('[DevengersAuth] Unauthorized access attempt to admin page. Redirecting to login.');
                window.location.replace(`/login?redirect=${encodeURIComponent(currentPage)}`);
            }
        }
    },

    updateNavbar(user) {
        const profileBtns = document.querySelectorAll('.nav-profile-btn');
        const loginLinks = Array.from(document.querySelectorAll('a[href="login.html"], a[href="/login"]')).filter(
            el => el.closest('nav') || el.closest('footer') || el.classList.contains('nav-auth-link')
        );
        const signupLinks = Array.from(document.querySelectorAll('a[href="register.html"], a[href="/register"]')).filter(
            el => el.closest('nav') || el.closest('footer') || el.classList.contains('nav-auth-link')
        );

        // Inject DevCircle link right before About on desktop navbars if missing
        document.querySelectorAll('nav').forEach(navEl => {
            if (navEl.querySelector('a[href="/devcircle"], a[href="/studentverse"], a[href="devcircle.html"]')) return;
            const aboutLink = navEl.querySelector('a[href="/about"], a[href="about.html"]');
            if (!aboutLink || !aboutLink.parentElement) return;
            const dcLink = document.createElement('a');
            dcLink.href = '/devcircle';
            dcLink.textContent = 'DevCircle';
            dcLink.className = (aboutLink.className || 'nav-link').replace(/\bactive\b/g, '').trim();
            dcLink.setAttribute('title', 'DevCircle — Developer Network & Community');
            aboutLink.parentElement.insertBefore(dcLink, aboutLink);
        });

        // Set active state on current page link consistently (handles clean URLs and .html)
        const normalizeNavKey = (raw) => {
            const base = String(raw || '').split(/[?#]/)[0].replace(/^\//, '').replace(/\.html$/i, '').toLowerCase();
            return (!base || base === 'index') ? 'index' : base;
        };
        const currentPageKey = normalizeNavKey(window.location.pathname);
        const navLinks = document.querySelectorAll('.nav-link');
        navLinks.forEach(link => {
            const hrefKey = normalizeNavKey(link.getAttribute('href'));
            if (hrefKey === currentPageKey) {
                link.classList.add('active');
            } else {
                link.classList.remove('active');
            }
        });

        if (user) {
            user = this._unwrapUser(user);
            document.documentElement.classList.add('devengers-logged-in');
            // Always hold user's real photo in every navbar; only fall back to default WebP avatar (never raw keys/initials)
            const resolvedUrl = this._resolveBestAvatarUrl(user);
            const cachedThumb = (resolvedUrl && !resolvedUrl.startsWith('data:image/')) ? this.getCachedAvatarThumb(resolvedUrl) : '';
            const avatarSrc = cachedThumb || resolvedUrl || this.DEFAULT_AVATAR;
            const renderSig = resolvedUrl || this.DEFAULT_AVATAR;
            profileBtns.forEach(btn => {
                btn.href = '/profile';
                btn.setAttribute('title', `My Profile (${user.name || user.email || 'Member'})`);
                const prevRendered = btn.dataset.renderedAvatar || '';
                const existingImg = btn.querySelector('.nav-profile-inner img');
                if (prevRendered === renderSig && existingImg) {
                    return;
                }
                btn.dataset.renderedAvatar = renderSig;

                btn.innerHTML = '<span class="sr-only">Profile</span>';
                const inner = document.createElement('span');
                inner.className = 'nav-profile-inner';
                inner.title = user.name || 'Member';
                inner.style.backgroundImage = '';

                const img = document.createElement('img');
                img.loading = 'eager';
                img.decoding = 'sync';
                img.setAttribute('fetchpriority', 'high');
                if (!avatarSrc.startsWith('data:')) img.referrerPolicy = 'no-referrer';
                img.src = avatarSrc;
                img.alt = user.name || 'Profile';
                img.className = 'w-full h-full object-cover rounded-full';
                const defaultAv = this.DEFAULT_AVATAR;
                img.onerror = function() {
                    if (cachedThumb && resolvedUrl && img.src === cachedThumb && resolvedUrl !== cachedThumb) {
                        img.src = resolvedUrl;
                        return;
                    }
                    if (/^\/?Assets\/uploads\//i.test(resolvedUrl) && !img.dataset.triedRender) {
                        img.dataset.triedRender = '1';
                        img.src = 'https://devengers-api.onrender.com/' + resolvedUrl.replace(/^\//, '');
                        return;
                    }
                    if (!img.dataset.triedDefault) {
                        img.dataset.triedDefault = '1';
                        img.src = defaultAv;
                    }
                };
                inner.appendChild(img);
                btn.appendChild(inner);
                if (resolvedUrl && resolvedUrl !== this.DEFAULT_AVATAR && !resolvedUrl.startsWith('data:') && !cachedThumb) {
                    this.cacheNavbarAvatarThumbnail(resolvedUrl);
                }
            });

            // Hide Login/Logout button from top navbar when logged in (keeps only profile avatar ring; Logout lives in /settings)
            loginLinks.forEach(link => {
                if (link.closest('nav')) {
                    link.classList.add('hidden', 'nav-auth-hidden');
                    link.style.setProperty('display', 'none', 'important');
                    link.onclick = null;
                } else {
                    link.innerHTML = 'MY PROFILE';
                    link.href = '/profile';
                    link.onclick = null;
                }
            });

            // Force-hide Sign Up button when logged in (overrides Tailwind .flex load order)
            signupLinks.forEach(link => {
                link.classList.add('hidden', 'nav-auth-hidden');
                link.style.setProperty('display', 'none', 'important');
            });
        } else {
            document.documentElement.classList.remove('devengers-logged-in');
            const prePaintStyle = document.getElementById('devengers-auth-prepaint');
            if (prePaintStyle) prePaintStyle.remove();

            profileBtns.forEach(btn => {
                btn.dataset.renderedAvatar = '';
                btn.href = '/profile';
                btn.setAttribute('title', 'My Profile (Sign In)');
                btn.innerHTML = `
                    <span class="sr-only">Profile</span>
                    <span class="nav-profile-inner">
                        <svg xmlns="http://www.w3.org/2000/svg" class="w-4 h-4 text-white" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
                            <path stroke-linecap="round" stroke-linejoin="round" d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z" />
                        </svg>
                    </span>
                `;
            });

            loginLinks.forEach(link => {
                link.classList.remove('hidden', 'nav-auth-hidden');
                link.style.removeProperty('display');
                link.innerHTML = 'LOGIN';
                link.href = '/login';
                link.onclick = null;
            });

            signupLinks.forEach(link => {
                link.classList.remove('hidden', 'nav-auth-hidden');
                link.style.removeProperty('display');
            });
        }

        // Render responsive mobile navigation drawer
        this.renderMobileDrawer(user);
    },

    renderMobileDrawer(user) {
        if (document.body) document.body.classList.remove('overflow-hidden');
        const fixedNav = document.querySelector('.devengers-navbar-fixed');
        const notch = document.querySelector('.devengers-navbar-notch');
        if (!notch) return;

        // 1. Ensure hamburger button exists in notch
        let menuBtn = document.getElementById('devengers-mobile-menu-btn');
        if (!menuBtn) {
            menuBtn = document.createElement('button');
            menuBtn.type = 'button';
            menuBtn.id = 'devengers-mobile-menu-btn';
            menuBtn.className = 'md:hidden flex items-center justify-center w-9 h-9 rounded-full bg-black/60 text-white border border-white/20 hover:border-[#CDFF29] transition-all active:scale-95 cursor-pointer ml-1.5 shrink-0 shadow-sm';
            menuBtn.setAttribute('aria-label', 'Toggle Navigation Menu');
            menuBtn.innerHTML = `
                <div class="hamburger-box">
                    <span class="hamburger-bar bar-top"></span>
                    <span class="hamburger-bar bar-mid"></span>
                    <span class="hamburger-bar bar-bot"></span>
                </div>
            `;
            menuBtn.onclick = (e) => {
                e.stopPropagation();
                this.toggleMobileDrawer();
            };

            // Append to the right cluster in the notch
            const rightCluster = notch.querySelector('.flex.items-center:last-child') || notch;
            rightCluster.appendChild(menuBtn);
        }

        // 2. Ensure left slide-in mobile sidebar backdrop + drawer live on document.body (outside rounded notch)
        let backdrop = document.getElementById('devengers-mobile-backdrop');
        if (!backdrop) {
            backdrop = document.createElement('div');
            backdrop.id = 'devengers-mobile-backdrop';
            backdrop.className = 'drawer-closed';
            backdrop.onclick = () => this.closeMobileDrawer();
            document.body.appendChild(backdrop);
        }

        let drawer = document.getElementById('devengers-mobile-drawer');
        if (!drawer) {
            drawer = document.createElement('aside');
            drawer.id = 'devengers-mobile-drawer';
            drawer.className = 'drawer-closed';
            drawer.setAttribute('aria-label', 'Mobile Sidebar Navigation');
            document.body.appendChild(drawer);

            // Escape closes sidebar
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape') this.closeMobileDrawer();
            });
        }

        if (!drawer) return;

        let currentPage = (window.location.pathname.split('/').pop() || 'index.html').replace(/\.html$/i, '') || 'index';
        const currentCatParam = (() => {
            try { return (new URLSearchParams(window.location.search).get('cat') || '').toLowerCase(); } catch (_) { return ''; }
        })();

        const svgIcon = (paths) => `<svg class="w-[18px] h-[18px] shrink-0 opacity-85" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
        const links = [
            { label: 'Home', href: '/', icon: svgIcon('<path d="M3 9.5L12 3l9 6.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1V9.5z"/>') },
            { label: 'Events', href: '/events', icon: svgIcon('<path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/>') },
            { label: 'Jobs', href: '/events?cat=Jobs', cat: 'jobs', icon: svgIcon('<rect width="20" height="14" x="2" y="7" rx="2"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/>') },
            { label: 'Internships', href: '/events?cat=Internships', cat: 'internships', icon: svgIcon('<path d="M12 2 2 7l10 5 10-5-10-5Z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/>') },
            { label: 'Learn', href: '/learn', icon: svgIcon('<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>') },
            { label: 'Campus Resource', href: '/campus', icon: svgIcon('<path d="M22 10v6M2 10l10-5 10 5-10 5z"/><path d="M6 12v5c3 3 9 3 12 0v-5"/>') },
            { label: 'DSA Streak', href: '/dsa', icon: svgIcon('<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>') },
            { label: 'Gallery', href: '/gallery', icon: svgIcon('<rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/>') },
            { label: 'Certificates', href: '/certificates', icon: svgIcon('<circle cx="12" cy="8" r="6"/><path d="M15.477 12.89 17 22l-5-3-5 3 1.523-9.11"/>') },
            { label: 'Refer Rank', href: '/refer-rank', icon: svgIcon('<path d="M18 20V10"/><path d="M12 20V4"/><path d="M6 20v-6"/>') },
            { label: 'DevCircle', href: '/devcircle', icon: svgIcon('<circle cx="12" cy="12" r="9"/><path d="M8.5 14.5c1.5 2 5.5 2 7 0"/><path d="M9 10h.01"/><path d="M15 10h.01"/>') },
            { label: 'About', href: '/about', icon: svgIcon('<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>') },
        ];

        let linksHtml = links.map(l => {
            const slugBase = l.href.split('?')[0].replace(/^\//, '').replace(/\.html$/i, '');
            const slug = slugBase || 'index';
            let isActive = '';
            if (l.cat) {
                isActive = (currentPage === 'events' && currentCatParam === l.cat) ? 'active' : '';
            } else if (slug === 'events') {
                isActive = (currentPage === 'events' && currentCatParam !== 'jobs' && currentCatParam !== 'internships') ? 'active' : '';
            } else {
                isActive = slug === currentPage ? 'active' : '';
            }
            return `<a href="${l.href}" class="mobile-drawer-link ${isActive}" onclick="window.DevengersAuth.closeMobileDrawer()"><span class="flex items-center gap-3">${l.icon}<span>${l.label}</span></span><svg class="w-3.5 h-3.5 opacity-40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="m9 18 6-6-6-6"/></svg></a>`;
        }).join('');

        const settingsGearSvg = `<svg class="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.604.852.997 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>`;
        let cachedSidebarUser = null;
        try {
            const rawSess = localStorage.getItem('devengers_user_session') || localStorage.getItem('devengers_user');
            if (rawSess) {
                const parsed = JSON.parse(rawSess);
                cachedSidebarUser = parsed && (parsed.user || parsed);
            }
        } catch (_) {}
        const hasAuthHint = Boolean(
            document.documentElement.classList.contains('devengers-logged-in') ||
            cachedSidebarUser ||
            localStorage.getItem('devengers_token')
        );
        const effectiveUser = user || (hasAuthHint ? (cachedSidebarUser || { name: 'My Account' }) : null);
        let authSectionHtml = '';
        if (effectiveUser) {
            const drawerAvatarSrc = this.escape(this._resolveBestAvatarUrl(effectiveUser));
            const drawerAvatarHtml = `<img src="${drawerAvatarSrc}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='${this.DEFAULT_AVATAR}';" alt="Avatar" class="w-8 h-8 rounded-full object-cover border border-[#CDFF29]/60 shrink-0 bg-[#1e1b4b]">`;

            authSectionHtml = `
                <div class="mobile-sidebar-footer">
                    <div class="flex items-center gap-2">
                        <a href="/profile" class="mobile-sidebar-profile-card flex-1 min-w-0" onclick="window.DevengersAuth.closeMobileDrawer()">
                            <div class="flex items-center gap-2.5 truncate">
                                ${drawerAvatarHtml}
                                <div class="min-w-0">
                                    <div class="text-xs font-bold truncate">${this.escape(effectiveUser.name || effectiveUser.email || 'My Profile')}</div>
                                    <div class="text-[10px] font-mono opacity-65">Public Profile &rarr;</div>
                                </div>
                            </div>
                        </a>
                        <a href="/settings" onclick="window.DevengersAuth.closeMobileDrawer()" aria-label="Settings" title="Settings" class="px-3.5 h-11 rounded-xl bg-[#CDFF29] text-black border border-black flex items-center justify-center gap-1.5 text-[11px] font-black uppercase tracking-wide shrink-0 shadow-sm">
                            ${settingsGearSvg}
                            <span>Settings</span>
                        </a>
                    </div>
                </div>
            `;
        } else {
            authSectionHtml = `
                <div class="mobile-sidebar-footer">
                    <a href="/login" class="block w-full text-center py-2.5 rounded-xl bg-[#CDFF29] text-black border border-black text-xs font-black uppercase tracking-wider hover:bg-white transition-colors shadow-sm" onclick="window.DevengersAuth.closeMobileDrawer()">
                        Sign In to Your Profile
                    </a>
                </div>
            `;
        }

        drawer.innerHTML = `
            <div class="mobile-sidebar-header">
                <a href="/" class="flex items-center gap-2 select-none" onclick="window.DevengersAuth.closeMobileDrawer()">
                    <span class="font-black text-xl tracking-tight uppercase" style="-webkit-text-stroke: 1.5px black; color: #CDFF29; text-shadow: 2px 2px 0px #000;">DEVENGERS</span>
                </a>
                <button type="button" onclick="window.DevengersAuth.closeMobileDrawer()" class="mobile-sidebar-close-btn" aria-label="Collapse sidebar">
                    <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m11 17-5-5 5-5"/><path d="m18 17-5-5 5-5"/></svg>
                </button>
            </div>
            <div class="mobile-sidebar-scroll">
                <div class="mobile-sidebar-cta-wrap flex flex-col gap-2">
                    <a href="/refer-rank" class="mobile-sidebar-refer-pill" onclick="window.DevengersAuth.closeMobileDrawer()">
                        <span>Refer &amp; Earn</span>
                        <span class="text-[10px] font-black uppercase bg-[#CDFF29] text-black px-2 py-0.5 rounded-full">Win Prizes</span>
                    </a>
                    ${!(window.DevengersApp && window.DevengersApp.isStandalone()) ? `
                    <button type="button" onclick="window.DevengersAuth.closeMobileDrawer(); if(window.DevengersApp){window.DevengersApp.promptInstall();}"
                            class="mobile-sidebar-refer-pill cursor-pointer w-full text-left"
                            style="background:rgba(205,255,41,0.12);border-color:rgba(205,255,41,0.5);">
                        <span>Install Devengers App</span>
                        <span class="text-[10px] font-black uppercase bg-white text-black px-2 py-0.5 rounded-full">Get App</span>
                    </button>` : ''}
                </div>
                <div class="flex flex-col gap-0.5">
                    ${linksHtml}
                </div>
            </div>
            ${authSectionHtml}
        `;
    },

    closeMobileDrawer() {
        const drawer = document.getElementById('devengers-mobile-drawer');
        const backdrop = document.getElementById('devengers-mobile-backdrop');
        const menuBtn = document.getElementById('devengers-mobile-menu-btn');
        if (drawer) {
            drawer.classList.remove('drawer-open');
            drawer.classList.add('drawer-closed');
        }
        if (backdrop) {
            backdrop.classList.remove('drawer-open');
            backdrop.classList.add('drawer-closed');
        }
        if (menuBtn) menuBtn.classList.remove('menu-open');
        document.body.classList.remove('overflow-hidden');
    },

    toggleMobileDrawer() {
        const drawer = document.getElementById('devengers-mobile-drawer');
        const backdrop = document.getElementById('devengers-mobile-backdrop');
        const menuBtn = document.getElementById('devengers-mobile-menu-btn');
        if (!drawer) return;
        const isOpen = drawer.classList.contains('drawer-open');
        if (isOpen) {
            this.closeMobileDrawer();
        } else {
            drawer.classList.remove('drawer-closed');
            drawer.classList.add('drawer-open');
            if (backdrop) {
                backdrop.classList.remove('drawer-closed');
                backdrop.classList.add('drawer-open');
            }
            if (menuBtn) menuBtn.classList.add('menu-open');
            document.body.classList.add('overflow-hidden');
        }
    },

    async login(email, password, otp = null) {
        try {
            const payload = { email, password };
            if (otp) {
                payload.otp = otp;
            }
            const res = await fetch('/api/auth/login', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const data = await res.json();
            
            if (data.requires_otp) {
                return {
                    requires_otp: true,
                    message: data.message,
                    dev_otp: data.dev_otp
                };
            }

            if (res.ok && data.success) {
                try {
                    sessionStorage.removeItem('devengers_auth_verified_tok');
                    sessionStorage.removeItem('devengers_auth_verified_ts');
                } catch (e) {}
                if (data.token) {
                    localStorage.setItem('devengers_token', data.token);
                }
                if (data.user) {
                    try {
                        localStorage.setItem('devengers_user_session', JSON.stringify(data.user));
                        localStorage.setItem('devengers_avatar_cache', JSON.stringify({
                            id: data.user.id || '',
                            email: data.user.email || '',
                            name: data.user.name || '',
                            avatar_url: data.user.avatar_url || ''
                        }));
                    } catch(e) {}
                    if (typeof this.cacheNavbarAvatarThumbnail === 'function') {
                        this.cacheNavbarAvatarThumbnail(data.user.avatar_url || '');
                    }
                }
                this.currentUser = data.user;
                if (window.DevengersNotifications && window.DevengersNotifications.resetOwnerConnectOnLogin) {
                    window.DevengersNotifications.resetOwnerConnectOnLogin();
                }
                if (typeof window.DevengersTrack === 'function') {
                    window.DevengersTrack('login', { method: otp ? 'email_otp' : 'email' });
                }
                return { success: true, user: data.user, redirect: data.redirect };
            }
            return { success: false, error: data.error || 'Invalid credentials' };
        } catch (err) {
            return { success: false, error: 'Network connection failed. Please try again.' };
        }
    },

    async sendPasswordResetOtp(email) {
        try {
            const res = await fetch('/api/auth/send-otp', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email: (email || '').trim().toLowerCase(), purpose: 'Password Reset' })
            });
            const data = await res.json();
            return data;
        } catch (err) {
            return { success: false, error: 'Network connection failed. Please try again.' };
        }
    },

    async resetPassword(email, otp, newPassword, confirmPassword) {
        try {
            const res = await fetch('/api/auth/reset-password', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    email: (email || '').trim().toLowerCase(),
                    otp: (otp || '').trim(),
                    password: newPassword,
                    confirm_password: confirmPassword || newPassword
                })
            });
            const data = await res.json();
            return data;
        } catch (err) {
            return { success: false, error: 'Network connection failed. Please try again.' };
        }
    },

    async logout() {
        try {
            await fetch('/api/auth/logout', { method: 'POST' });
        } catch (e) {}
        try {
            localStorage.removeItem('devengers_token');
            localStorage.removeItem('devengers_user_session');
            localStorage.removeItem('devengers_avatar_cache');
            localStorage.removeItem('devengers_nav_avatar_thumb');
            localStorage.removeItem('devengers_rr_cache');
            sessionStorage.removeItem('devengers_auth_verified_tok');
            sessionStorage.removeItem('devengers_auth_verified_ts');
        } catch(e) {}
        document.documentElement.classList.remove('devengers-logged-in');
        this.currentUser = null;
        window.location.href = '/login';
    },

    async requireAdmin() {
        const user = await this.checkSession();
        if (!user || user.role !== 'admin') {
            const currentPage = window.location.pathname.split('/').pop();
            window.location.replace(`/login?redirect=${encodeURIComponent(currentPage)}`);
            return null;
        }
        return user;
    }
};

/**
 * Real-time Notifications Client.
 * Displays unread indicators and a floating dropdown across every page.
 * Synchronizes with database and localStorage for instant, reliable state persistence.
 */
window.DevengersNotifications = {
    notifications: [],
    unreadCount: 0,
    isOpen: false,
    pollTimer: null,

    resetOwnerConnectOnLogin() {
        try {
            const readList = JSON.parse(localStorage.getItem('devengers_read_notifs') || '[]');
            const filtered = Array.isArray(readList) ? readList.filter(id => id !== 'notif_owner_connect') : [];
            localStorage.setItem('devengers_read_notifs', JSON.stringify(filtered));
        } catch (e) {}
    },

    async fetchNotifications() {
        try {
            const token = localStorage.getItem('devengers_token');
            const headers = token ? { 'Authorization': `Bearer ${token}` } : {};
            const res = await fetch('/api/notifications', { headers });
            if (res.ok) {
                const data = await res.json();
                if (data.success) {
                    const rawList = data.notifications || [];
                    let parsedRead = [];
                    try {
                        const tmp = JSON.parse(localStorage.getItem('devengers_read_notifs') || '[]');
                        if (Array.isArray(tmp)) parsedRead = tmp;
                    } catch (_) {}
                    const readSet = new Set(parsedRead);
                    const isLoggedIn = Boolean(window.DevengersAuth && window.DevengersAuth.currentUser);
                    
                    this.notifications = rawList
                        .map(n => {
                            const isRead = isLoggedIn ? Boolean(n.is_read) : Boolean(n.is_read || readSet.has(n.id));
                            return { ...n, is_read: isRead };
                        })
                        .sort((a, b) => {
                            const aOwner = a.type === 'owner' || a.id === 'notif_owner_connect';
                            const bOwner = b.type === 'owner' || b.id === 'notif_owner_connect';
                            if (aOwner && !bOwner) return -1;
                            if (!aOwner && bOwner) return 1;
                            return (Date.parse(b.created_at || 0) || 0) - (Date.parse(a.created_at || 0) || 0);
                        });

                    this.unreadCount = this.notifications.filter(n => !n.is_read).length;
                    this.updateUI();
                }
            }
        } catch (e) {
            console.warn('[DevengersNotifications] Fetch failed:', e);
        }
    },

    updateUI() {
        const dots = document.querySelectorAll('.nav-notification-dot, #nav-notification-dot');
        dots.forEach(dot => {
            if (this.unreadCount > 0) {
                dot.classList.remove('hidden');
                dot.style.display = 'block';
            } else {
                dot.classList.add('hidden');
                dot.style.display = 'none';
            }
        });

        const panel = document.getElementById('nav-notifications-dropdown');
        if (panel && this.isOpen) {
            this.renderList(panel);
        }
    },

    toggleDropdown(e) {
        if (e) {
            e.preventDefault();
            e.stopPropagation();
        }
        this.isOpen = !this.isOpen;
        let panel = document.getElementById('nav-notifications-dropdown');
        if (!panel) {
            panel = this.createDropdown();
        }
        const triggerBtn = (e && e.currentTarget) || document.querySelector('.nav-notification-btn, #nav-notification-btn, [title="Notifications"]');
        if (this.isOpen) {
            this.renderList(panel);
            this.positionDropdown(panel, triggerBtn);
            panel.classList.remove('hidden');
            if (!this.notifications || this.notifications.length === 0) {
                this.fetchNotifications();
            }
        } else {
            panel.classList.add('hidden');
        }
    },

    positionDropdown(panel, triggerBtn) {
        if (!panel) return;
        const btn = triggerBtn || document.querySelector('.nav-notification-btn, #nav-notification-btn, [title="Notifications"]');
        if (window.innerWidth <= 639) {
            const topPx = btn ? Math.round(btn.getBoundingClientRect().bottom + 10) : 72;
            panel.style.top = `${Math.max(58, Math.min(topPx, 120))}px`;
            panel.style.left = '12px';
            panel.style.right = '12px';
            return;
        }
        panel.style.left = '';
        if (btn) {
            const rect = btn.getBoundingClientRect();
            const topPx = Math.round(rect.bottom + 12);
            const rightPx = Math.max(16, Math.round(window.innerWidth - rect.right - 8));
            panel.style.top = `${topPx}px`;
            panel.style.right = `${rightPx}px`;
        } else {
            panel.style.top = '88px';
            panel.style.right = '24px';
        }
    },

    createDropdown() {
        let panel = document.getElementById('nav-notifications-dropdown');
        if (panel) return panel;

        panel = document.createElement('div');
        panel.id = 'nav-notifications-dropdown';
        // Append to body so navbar overflow:hidden never clips the dropdown on desktop
        panel.className = 'fixed w-[calc(100vw-24px)] sm:w-96 max-h-[480px] bg-[#121216] border-2 border-white/25 rounded-3xl shadow-2xl z-[9999] flex flex-col overflow-hidden text-white backdrop-blur-2xl hidden';
        document.body.appendChild(panel);

        // Close on click outside (ignore clicks on notification bell trigger & its SVG)
        if (!this._outsideClickBound) {
            this._outsideClickBound = true;
            document.addEventListener('click', (ev) => {
                const p = document.getElementById('nav-notifications-dropdown');
                if (this.isOpen && p && !p.contains(ev.target) && !ev.target.closest('.nav-notification-btn, #nav-notification-btn, [title="Notifications"]')) {
                    this.isOpen = false;
                    p.classList.add('hidden');
                }
            });
            window.addEventListener('resize', () => {
                const p = document.getElementById('nav-notifications-dropdown');
                if (this.isOpen && p) this.positionDropdown(p);
            }, { passive: true });
        }

        return panel;
    },

    getIconBadge(n) {
        const isOwner = n.type === 'owner' || n.id === 'notif_owner_connect';
        if (isOwner) {
            return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-[#0A66C2] text-white inline-flex items-center justify-center shrink-0 shadow-sm"><svg class="w-4 h-4 fill-current" viewBox="0 0 24 24"><path d="M19 3a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h14m-.5 15.5v-5.3a3.26 3.26 0 0 0-3.26-3.26c-.85 0-1.84.52-2.28 1.3v-1.11h-2.79v8.37h2.79v-4.93c0-.77.62-1.4 1.39-1.4a1.4 1.4 0 0 1 1.4 1.4v4.93h2.75M6.88 8.56a1.68 1.68 0 0 0 1.68-1.68c0-.93-.75-1.69-1.68-1.69a1.69 1.69 0 0 0-1.69 1.69c0 .93.76 1.68 1.69 1.68m1.39 9.94v-8.37H5.5v8.37h2.77z"/></svg></span>`;
        }
        const hay = `${n.type || ''} ${n.title || ''} ${n.link_url || ''}`.toLowerCase();
        if (n.type === 'comment' || hay.includes('comment') || hay.includes('reply')) {
            return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-emerald-500/20 text-emerald-400 border border-emerald-500/35 inline-flex items-center justify-center shrink-0"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg></span>`;
        }
        if (hay.includes('streak') || hay.includes('dsa') || hay.includes('potd') || hay.includes('problem')) {
            return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-orange-500/20 text-orange-400 border border-orange-500/35 inline-flex items-center justify-center shrink-0"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg></span>`;
        }
        if (hay.includes('course') || hay.includes('learn') || hay.includes('pyq') || hay.includes('campus')) {
            return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-sky-500/20 text-sky-400 border border-sky-500/35 inline-flex items-center justify-center shrink-0"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg></span>`;
        }
        if (n.type === 'event' || hay.includes('hackathon') || hay.includes('intern') || hay.includes('job') || hay.includes('event') || hay.includes('refer')) {
            return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-[#7B42F6]/25 text-[#CDFF29] border border-[#7B42F6]/45 inline-flex items-center justify-center shrink-0"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg></span>`;
        }
        if (n.type === 'system' || hay.includes('security') || hay.includes('cert')) {
            return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-amber-500/20 text-amber-300 border border-amber-500/35 inline-flex items-center justify-center shrink-0"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg></span>`;
        }
        return `<span class="notif-icon-badge w-8 h-8 rounded-xl bg-[#7B42F6]/20 text-violet-300 border border-[#7B42F6]/40 inline-flex items-center justify-center shrink-0"><svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2z"/></svg></span>`;
    },

    cleanTitle(raw) {
        return String(raw || '').replace(/^\s*[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]\s*/u, '').trim() || 'Update';
    },

    renderList(panel) {
        let itemsHtml = '';
        if (this.notifications.length === 0) {
            itemsHtml = `
                <div class="notif-empty-state py-10 px-6 text-center text-gray-400 text-xs flex flex-col items-center gap-2">
                    <span class="w-10 h-10 rounded-2xl bg-white/5 border border-white/10 inline-flex items-center justify-center text-gray-400">
                        <svg class="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
                    </span>
                    <span class="font-medium">No notifications right now</span>
                </div>
            `;
        } else {
            const ordered = [...this.notifications].sort((a, b) => {
                const aOwner = a.type === 'owner' || a.id === 'notif_owner_connect';
                const bOwner = b.type === 'owner' || b.id === 'notif_owner_connect';
                if (aOwner && !bOwner) return -1;
                if (!aOwner && bOwner) return 1;
                return (Date.parse(b.created_at || 0) || 0) - (Date.parse(a.created_at || 0) || 0);
            });
            itemsHtml = ordered.map(n => {
                const isUnread = !n.is_read;
                const rawUrl = String(n.link_url || '').trim();
                const isSafeUrl = /^https?:\/\//i.test(rawUrl) || (rawUrl.startsWith('/') && !rawUrl.startsWith('//'));
                const isExternal = Boolean(isSafeUrl && /^https?:\/\//i.test(rawUrl));
                const isOwner = n.type === 'owner' || n.id === 'notif_owner_connect';
                const icon = this.getIconBadge(n);
                const safeUrl = isSafeUrl ? this.escape(rawUrl) : '#';
                const targetAttr = isExternal ? 'target="_blank" rel="noopener noreferrer"' : '';
                const shortTitle = this.escape(this.cleanTitle(n.title));
                return `
                    <a href="${safeUrl}" ${targetAttr} data-notif-id="${this.escape(n.id)}" data-notif-url="${safeUrl}" onclick="window.DevengersNotifications.handleItemClick(this.dataset.notifId, this.dataset.notifUrl, event)" class="notif-row px-3.5 py-3 border-b border-white/5 hover:bg-white/5 transition-colors flex items-center gap-3 text-left ${isUnread ? 'notif-row-unread bg-[#7B42F6]/20' : ''} ${isOwner ? 'notif-row-pinned' : ''}">
                        ${icon}
                        <div class="flex-1 min-w-0">
                            <div class="flex items-center justify-between gap-2">
                                <h4 class="notif-row-title text-[13px] font-semibold text-white leading-snug line-clamp-2">${shortTitle}</h4>
                                ${isUnread ? '<span class="notif-unread-dot w-2 h-2 rounded-full bg-[#CDFF29] shrink-0"></span>' : ''}
                            </div>
                            <div class="flex items-center gap-2 mt-0.5">
                                <span class="notif-row-time text-[10.5px] font-medium text-gray-400">${this.timeAgo(n.created_at)}</span>
                                ${isOwner ? '<span class="notif-row-ext text-[10px] font-bold text-[#38BDF8] tracking-wide">Pinned &bull; LinkedIn ↗</span>' : ''}
                            </div>
                        </div>
                    </a>
                `;
            }).join('');
        }

        panel.innerHTML = `
            <div class="notif-panel-header px-4 py-3 border-b border-white/10 flex items-center justify-between bg-black/50">
                <div class="flex items-center gap-2">
                    <span class="w-6 h-6 rounded-lg bg-[#7B42F6]/25 text-[#CDFF29] inline-flex items-center justify-center">
                        <svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
                    </span>
                    <h3 class="notif-panel-title text-[13px] font-bold text-white tracking-tight">Notifications</h3>
                    ${this.unreadCount > 0 ? `<span class="notif-count-pill bg-[#CDFF29] text-black text-[10px] font-bold px-1.5 py-0.5 rounded-full leading-none">${this.unreadCount}</span>` : ''}
                </div>
                ${this.unreadCount > 0 ? `
                    <button type="button" onclick="window.DevengersNotifications.markAllRead()" class="notif-mark-read-btn text-[10.5px] font-bold text-[#CDFF29] hover:underline cursor-pointer">
                        Mark read
                    </button>
                ` : ''}
            </div>
            <div class="notif-scroll-area overflow-y-auto max-h-[360px]">
                ${itemsHtml}
            </div>
        `;
    },

    async markAllRead() {
        let parsedRead = [];
        try {
            const tmp = JSON.parse(localStorage.getItem('devengers_read_notifs') || '[]');
            if (Array.isArray(tmp)) parsedRead = tmp;
        } catch (_) {}
        const readSet = new Set(parsedRead);
        this.notifications.forEach(n => {
            n.is_read = true;
            readSet.add(n.id);
        });
        localStorage.setItem('devengers_read_notifs', JSON.stringify(Array.from(readSet)));
        this.unreadCount = 0;
        this.updateUI();

        try {
            const token = localStorage.getItem('devengers_token');
            const headers = { 'Content-Type': 'application/json' };
            if (token) headers['Authorization'] = `Bearer ${token}`;
            await fetch('/api/notifications/mark-read', {
                method: 'POST',
                headers,
                body: JSON.stringify({ all: true })
            });
        } catch (e) {}
    },

    async handleItemClick(id, url, e) {
        if (e) e.preventDefault();
        let parsedRead = [];
        try {
            const tmp = JSON.parse(localStorage.getItem('devengers_read_notifs') || '[]');
            if (Array.isArray(tmp)) parsedRead = tmp;
        } catch (_) {}
        const readSet = new Set(parsedRead);
        readSet.add(id);
        localStorage.setItem('devengers_read_notifs', JSON.stringify(Array.from(readSet)));

        const notif = this.notifications.find(n => n.id === id);
        if (notif && !notif.is_read) {
            notif.is_read = true;
            this.unreadCount = Math.max(0, this.unreadCount - 1);
            this.updateUI();
        }

        try {
            const token = localStorage.getItem('devengers_token');
            const headers = { 'Content-Type': 'application/json' };
            if (token) headers['Authorization'] = `Bearer ${token}`;
            await fetch('/api/notifications/mark-read', {
                method: 'POST',
                headers,
                body: JSON.stringify({ notification_ids: [id] })
            });
        } catch (e) {}

        const cleanUrl = String(url || '').trim();
        const isSafeUrl = /^https?:\/\//i.test(cleanUrl) || (cleanUrl.startsWith('/') && !cleanUrl.startsWith('//'));
        if (cleanUrl && cleanUrl !== '#' && isSafeUrl) {
            if (/^https?:\/\//i.test(cleanUrl)) {
                window.open(cleanUrl, '_blank', 'noopener,noreferrer');
            } else {
                window.location.href = cleanUrl;
            }
        }
    },

    escape(str) {
        if (!str) return '';
        return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    },

    timeAgo(dateStr) {
        try {
            const date = new Date(dateStr);
            const seconds = Math.floor((new Date() - date) / 1000);
            if (seconds < 60) return 'Just now';
            const minutes = Math.floor(seconds / 60);
            if (minutes < 60) return `${minutes}m ago`;
            const hours = Math.floor(minutes / 60);
            if (hours < 24) return `${hours}h ago`;
            const days = Math.floor(hours / 24);
            return `${days}d ago`;
        } catch (e) {
            return 'Recently';
        }
    }
};

// Auto check session, zero-flicker cached render (immediately when navbar parses!), and 25s live poll
(function() {
    let initialized = false;
    let earlyApplied = false;

    function tryEarlyNavbarPaint() {
        if (earlyApplied) return true;
        const notch = document.querySelector('.devengers-navbar-notch');
        if (notch && document.body) {
            const hasFullRightBar = Boolean(notch.querySelector('a[href="register.html"], a[href="/register"], #auth-nav-slot, #devengers-mobile-menu-btn'));
            window.DevengersAuth.applyFastCachedState();
            if (hasFullRightBar) {
                earlyApplied = true;
                return true;
            }
        }
        return false;
    }

    function init() {
        if (initialized) return;
        initialized = true;
        window.DevengersAuth.applyFastCachedState();
        window.DevengersAuth.updateNavbar(window.DevengersAuth.currentUser);
        window.DevengersAuth.checkSession();
        if (!window.DevengersNotifications.pollTimer) {
            window.DevengersNotifications.pollTimer = setInterval(() => {
                if (document.hidden) return;
                window.DevengersNotifications.fetchNotifications();
            }, 120000);
        }
    }

    if (!tryEarlyNavbarPaint() && typeof MutationObserver !== 'undefined') {
        const obs = new MutationObserver(() => {
            if (tryEarlyNavbarPaint()) obs.disconnect();
        });
        obs.observe(document.documentElement, { childList: true, subtree: true });
        document.addEventListener('DOMContentLoaded', () => obs.disconnect(), { once: true });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();


// Cross-tab & same-tab instant profile avatar sync (zero reload required!)
window.addEventListener('storage', function(e) {
    if (e.key === 'devengers_user_session' && !e.newValue) {
        document.documentElement.classList.remove('devengers-logged-in');
        if (window.DevengersAuth) {
            window.DevengersAuth.currentUser = null;
            if (typeof window.DevengersAuth.updateNavbar === 'function') {
                window.DevengersAuth.updateNavbar(null);
            }
        }
        return;
    }
    if (e.key === 'devengers_user_session' || e.key === 'devengers_avatar_cache') {
        try {
            const rawSess = localStorage.getItem('devengers_user_session');
            const parsed = rawSess ? JSON.parse(rawSess) : null;
            const u = parsed && (parsed.user || parsed);
            if (u && window.DevengersAuth && typeof window.DevengersAuth.updateNavbar === 'function') {
                document.querySelectorAll('.nav-profile-btn').forEach(b => { b.dataset.renderedAvatar = ''; });
                window.DevengersAuth.currentUser = u;
                window.DevengersAuth.updateNavbar(u);
            }
        } catch (_) {}
    }
});
window.addEventListener('devengers:profile-updated', function(e) {
    const u = e && e.detail;
    if (u && window.DevengersAuth && typeof window.DevengersAuth.updateNavbar === 'function') {
        document.querySelectorAll('.nav-profile-btn').forEach(b => { b.dataset.renderedAvatar = ''; });
        window.DevengersAuth.currentUser = u;
        if (u.avatar_url && typeof window.DevengersAuth.cacheNavbarAvatarThumbnail === 'function') {
            window.DevengersAuth.cacheNavbarAvatarThumbnail(u.avatar_url);
        }
        window.DevengersAuth.updateNavbar(u);
    }
});

// Global safety net: if any remote DB row still serves a legacy local Assets/*.png|.jpg|.jpeg path, swap seamlessly to .webp
document.addEventListener('error', function(e) {
    const img = e.target;
    if (!img || img.tagName !== 'IMG' || img.dataset.webpRetried) return;
    const raw = img.getAttribute('src') || '';
    if (/^(?:\/|\.?\/)?Assets\//i.test(raw) && /\.(?:png|jpe?g)(\?.*)?$/i.test(raw)) {
        img.dataset.webpRetried = '1';
        img.src = raw.replace(/\.(?:png|jpe?g)(\?.*)?$/i, '.webp$1');
    }
}, true);

// 60-second Guest "Sign Up for Free" popup (never shown to logged-in users or on auth pages)
(function initGuestSignupPopup() {
    const DISMISS_KEY = 'devengers_signup_popup_dismissed';
    const DELAY_MS = 60000;
    const path = (window.location.pathname || '').toLowerCase();
    if (/^\/(login|register|forgot-password|reset-password|404|500)/.test(path)) return;

    function isSignedInNow() {
        try {
            if (document.documentElement.classList.contains('devengers-logged-in')) return true;
            if (window.DevengersAuth && window.DevengersAuth.currentUser) return true;
            if (localStorage.getItem('devengers_token')) return true;
            const s = localStorage.getItem('devengers_user_session');
            if (s && s !== 'null') return true;
        } catch (_) {}
        return false;
    }

    if (isSignedInNow()) return;

    function showPopup() {
        const curPath = (window.location.pathname || '').toLowerCase();
        if (/^\/(login|register|forgot-password|reset-password|404|500|dvg-studio-)/.test(curPath)) return;
        if (isSignedInNow()) return;
        if (document.getElementById('dv-guest-signup-popup')) return;

        const isLight = document.documentElement.getAttribute('data-theme') === 'peach';
        const wrap = document.createElement('div');
        wrap.id = 'dv-guest-signup-popup';
        wrap.setAttribute('role', 'dialog');
        wrap.setAttribute('aria-modal', 'true');
        wrap.setAttribute('aria-label', 'Sign up free to unlock all features');
        wrap.style.cssText = 'position:fixed;inset:0;z-index:9990;display:flex;align-items:center;justify-content:center;padding:16px;background:rgba(0,0,0,0.68);backdrop-filter:blur(6px);';

        const cardBg = isLight ? '#FFFFFF' : '#14141c';
        const cardInk = isLight ? '#111827' : '#FFFFFF';
        const subInk = isLight ? '#4B5563' : '#A1A1AA';
        const borderCol = isLight ? '#111827' : 'rgba(205,255,41,0.45)';
        const secBg = isLight ? '#F3F4F6' : 'rgba(255,255,255,0.08)';
        const secInk = isLight ? '#111827' : '#E4E4E7';

        wrap.innerHTML = `
            <div style="position:relative;width:100%;max-width:420px;background:${cardBg};color:${cardInk};border:2px solid ${borderCol};border-radius:22px;padding:28px 24px 24px;box-shadow:0 24px 60px rgba(0,0,0,0.45);text-align:center;font-family:inherit;">
                <button type="button" id="dv-gsp-close" aria-label="Close popup" style="position:absolute;top:12px;right:12px;width:34px;height:34px;border-radius:9999px;border:none;background:${secBg};color:${secInk};font-size:20px;font-weight:700;cursor:pointer;line-height:1;">&times;</button>
                <div style="display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:9999px;background:#7B42F6;color:#FFFFFF;font-size:11px;font-weight:800;letter-spacing:0.06em;text-transform:uppercase;margin-bottom:14px;">Unlock Everything Free</div>
                <h2 style="margin:0 0 8px;font-size:24px;font-weight:900;letter-spacing:-0.02em;line-height:1.15;color:${cardInk};">Join Devengers for Free</h2>
                <p style="margin:0 0 20px;font-size:13.5px;line-height:1.5;color:${subInk};">Create your free account to track your DSA streak, share projects, post on DevCircle, earn referral rewards &amp; grab your official Ambassador card.</p>
                <div style="display:flex;flex-direction:column;gap:10px;">
                    <a href="/register" id="dv-gsp-cta" style="display:flex;align-items:center;justify-content:center;gap:8px;width:100%;padding:12px 18px;border-radius:9999px;background:#CDFF29;color:#000000;border:2px solid #000000;font-weight:900;font-size:13px;text-transform:uppercase;letter-spacing:0.05em;text-decoration:none;">Sign Up Free &rarr;</a>
                    <div style="display:flex;gap:8px;">
                        <a href="/login" style="flex:1;padding:10px 14px;border-radius:9999px;background:${secBg};color:${secInk};font-weight:700;font-size:12px;text-decoration:none;border:1px solid rgba(148,163,184,0.3);">Login</a>
                        <button type="button" id="dv-gsp-later" style="flex:1;padding:10px 14px;border-radius:9999px;background:transparent;color:${subInk};font-weight:700;font-size:12px;cursor:pointer;border:1px solid rgba(148,163,184,0.3);">Maybe Later</button>
                    </div>
                </div>
            </div>
        `;

        const dismiss = () => {
            wrap.remove();
        };
        document.body.appendChild(wrap);
        wrap.addEventListener('click', (e) => { if (e.target === wrap) dismiss(); });
        const closeBtn = document.getElementById('dv-gsp-close');
        const laterBtn = document.getElementById('dv-gsp-later');
        if (closeBtn) closeBtn.addEventListener('click', dismiss);
        if (laterBtn) laterBtn.addEventListener('click', dismiss);
    }

    setInterval(showPopup, DELAY_MS);
})();

/* ==========================================================================
   Seamless Navigation Prefetcher (Speculation Rules + Hover/Touch Fallback)
   Prefetches static HTML from Vercel edge CDN only — zero Render API load.
   ========================================================================== */
(function initSeamlessPrefetch() {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;
    if (window.location.pathname.startsWith('/dvg-studio-')) return;

    const EXCLUDED = ['/api/', '/dvg-studio-', '/logout', '/login', '/register', '/settings', '/o/'];
    const prefetched = new Set();

    function isEligiblePath(url) {
        if (!url || url.origin !== window.location.origin) return false;
        const p = url.pathname || '';
        if (p === window.location.pathname && url.search === window.location.search) return false;
        if (/\.(pdf|zip|png|jpe?g|webp|svg|css|js|json|xml|ico)$/i.test(p)) return false;
        if (EXCLUDED.some(ex => p.startsWith(ex))) return false;
        return true;
    }

    // 1. Native Speculation Rules API (Chrome/Edge) for near-instant transitions
    try {
        if (HTMLScriptElement.supports && HTMLScriptElement.supports('speculationrules')) {
            const spec = document.createElement('script');
            spec.type = 'speculationrules';
            spec.textContent = JSON.stringify({
                prefetch: [{
                    where: {
                        and: [
                            { href_matches: '/*' },
                            { not: { href_matches: '/api/*' } },
                            { not: { href_matches: '/dvg-studio-*' } },
                            { not: { href_matches: '/o/*' } },
                            { not: { href_matches: '/login*' } },
                            { not: { href_matches: '/register*' } },
                            { not: { href_matches: '/settings*' } },
                            { not: { href_matches: '/logout*' } },
                            { not: { selector_matches: '[download], [target="_blank"], [data-no-prefetch]' } }
                        ]
                    },
                    eagerness: 'moderate'
                }]
            });
            document.head.appendChild(spec);
            return;
        }
    } catch (_) {}

    // 2. Lightweight hover/touch fallback for Safari & Firefox
    function prefetchLink(anchor) {
        if (!anchor || !anchor.href) return;
        if (anchor.hasAttribute('download') || anchor.target === '_blank' || anchor.hasAttribute('data-no-prefetch')) return;
        let url;
        try { url = new URL(anchor.href, window.location.origin); } catch (_) { return; }
        if (!isEligiblePath(url)) return;
        const key = url.pathname + url.search;
        if (prefetched.has(key)) return;
        prefetched.add(key);

        const link = document.createElement('link');
        link.rel = 'prefetch';
        link.as = 'document';
        link.href = key;
        document.head.appendChild(link);
    }

    const onIntent = (e) => {
        const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
        if (a) prefetchLink(a);
    };
    document.addEventListener('pointerenter', onIntent, { capture: true, passive: true });
    document.addEventListener('touchstart', onIntent, { capture: true, passive: true });
})();

/* ==========================================================================
   Lightweight In-Place SPA Soft-Navigation Router
   Swaps ONLY <main> + <title> on verified SAFE-NOW routes while keeping the
   navbar, fonts, theme, auth session & notification bell 100% mounted.
   Complex app pages gracefully use instant View Transitions + progress bar.
   ========================================================================== */
(function initSoftSpaRouter() {
    if (typeof window === 'undefined' || typeof document === 'undefined' || !window.history || !window.DOMParser) return;
    if (window.location.pathname.startsWith('/dvg-studio-')) return;

    const SAFE_SPA_PATHS = new Set(['/privacy', '/terms', '/contact', '/details', '/jobs']);
    const htmlCache = new Map();
    let activeAbort = null;
    let barTimer = null;
    let barResetTimer = null;
    let barSafetyTimer = null;
    let lastKey = normPath(window.location.pathname) + window.location.search;
    try { if ('scrollRestoration' in window.history) window.history.scrollRestoration = 'manual'; } catch (_) {}

    function normPath(p) {
        let s = String(p || '/').replace(/\.html$/i, '');
        if (s.length > 1 && s.endsWith('/')) s = s.slice(0, -1);
        return s || '/';
    }

    function showProgress(withSafety) {
        let bar = document.getElementById('dvg-spa-progress');
        if (!bar) {
            bar = document.createElement('div');
            bar.id = 'dvg-spa-progress';
            document.body.appendChild(bar);
        }
        clearTimeout(barTimer);
        clearTimeout(barResetTimer);
        clearTimeout(barSafetyTimer);
        bar.style.opacity = '1';
        bar.style.transform = 'scaleX(0.35)';
        barTimer = setTimeout(() => { if (bar) bar.style.transform = 'scaleX(0.82)'; }, 90);
        if (withSafety) {
            barSafetyTimer = setTimeout(forceHideProgress, 8000);
        }
    }

    function hideProgress() {
        const bar = document.getElementById('dvg-spa-progress');
        if (!bar) return;
        clearTimeout(barTimer);
        clearTimeout(barResetTimer);
        clearTimeout(barSafetyTimer);
        bar.style.transform = 'scaleX(1)';
        barTimer = setTimeout(() => {
            bar.style.opacity = '0';
            barResetTimer = setTimeout(() => { bar.style.transform = 'scaleX(0)'; }, 180);
        }, 120);
    }

    function forceHideProgress() {
        clearTimeout(barTimer);
        clearTimeout(barResetTimer);
        clearTimeout(barSafetyTimer);
        const bar = document.getElementById('dvg-spa-progress');
        if (bar) {
            bar.style.opacity = '0';
            bar.style.transform = 'scaleX(0)';
        }
    }

    function announceRoute(title) {
        let el = document.getElementById('dvg-spa-announcer');
        if (!el) {
            el = document.createElement('div');
            el.id = 'dvg-spa-announcer';
            el.setAttribute('aria-live', 'polite');
            el.setAttribute('aria-atomic', 'true');
            el.className = 'sr-only';
            document.body.appendChild(el);
        }
        el.textContent = '';
        setTimeout(() => { el.textContent = title || ''; }, 20);
    }

    function syncHeadSeo(nextDoc) {
        document.title = nextDoc.title || document.title;
        const curCanon = document.querySelector('link[rel="canonical"]');
        const nextCanon = nextDoc.querySelector('link[rel="canonical"]');
        if (curCanon && nextCanon && nextCanon.href) curCanon.href = nextCanon.href;

        const metaSelectors = [
            'meta[name="description"]',
            'meta[property="og:title"]',
            'meta[property="og:description"]',
            'meta[property="og:url"]',
            'meta[property="og:image"]',
            'meta[name="twitter:title"]',
            'meta[name="twitter:description"]',
            'meta[name="twitter:url"]',
            'meta[name="twitter:image"]'
        ];
        metaSelectors.forEach((sel) => {
            const nextEl = nextDoc.querySelector(sel);
            const curEl = document.querySelector(sel);
            if (nextEl && curEl) {
                curEl.setAttribute('content', nextEl.getAttribute('content') || '');
            } else if (nextEl && !curEl) {
                document.head.appendChild(nextEl.cloneNode(true));
            }
        });

        // Sync head JSON-LD structured data blocks cleanly
        Array.from(document.head.querySelectorAll('script[type="application/ld+json"]')).forEach((el) => el.remove());
        Array.from(nextDoc.head.querySelectorAll('script[type="application/ld+json"]')).forEach((el) => {
            const copy = document.createElement('script');
            copy.type = 'application/ld+json';
            copy.textContent = el.textContent || '';
            document.head.appendChild(copy);
        });
    }

    function canSoftNav(url) {
        if (!url || url.origin !== window.location.origin) return false;
        const cur = normPath(window.location.pathname);
        const nxt = normPath(url.pathname);
        return SAFE_SPA_PATHS.has(cur) && SAFE_SPA_PATHS.has(nxt);
    }

    async function fetchPageHtml(fullKey, signal) {
        const cached = htmlCache.get(fullKey);
        if (cached && (Date.now() - cached.ts) < 120000) return cached.text;
        const rawF = window.__devengersRawFetch || window.fetch;
        const res = await rawF(fullKey, { headers: { Accept: 'text/html' }, signal });
        if (!res || !res.ok) throw new Error('nav_fetch_failed');
        try {
            if (res.url && new URL(res.url, window.location.origin).origin !== window.location.origin) {
                throw new Error('nav_cross_origin');
            }
        } catch (e) { throw e; }
        const ct = (res.headers && res.headers.get('content-type')) || '';
        if (ct && !ct.toLowerCase().includes('text/html')) throw new Error('nav_not_html');
        const text = await res.text();
        if (htmlCache.size > 16) htmlCache.clear();
        htmlCache.set(fullKey, { ts: Date.now(), text });
        return text;
    }

    function runPageBodyScripts(nextDoc, nextMain) {
        // Run classic inline scripts from next <main> AND any trailing inline scripts after </footer>
        // (e.g. /contact, /details, /jobs place their page init script at the end of <body>).
        const seenCode = new Set();
        const allowedTypes = new Set(['', 'text/javascript', 'application/javascript']);
        const candidates = [
            ...Array.from(nextMain.querySelectorAll('script')),
            ...Array.from(nextDoc.body.querySelectorAll(':scope > script'))
        ];
        candidates.forEach((old) => {
            if (old.src) return;
            const t = (old.type || '').trim().toLowerCase();
            if (!allowedTypes.has(t)) return;
            const code = (old.textContent || '').trim();
            if (!code || seenCode.has(code)) return;
            seenCode.add(code);
            const s = document.createElement('script');
            s.textContent = code;
            document.body.appendChild(s);
            s.remove();
        });
    }

    async function softNavigate(url, push, savedScrollY) {
        const cleanPath = normPath(url.pathname);
        const fullKey = cleanPath + url.search;
        if (activeAbort) { try { activeAbort.abort(); } catch (_) {} }
        const ctrl = new AbortController();
        activeAbort = ctrl;
        showProgress(false);

        let html = '';
        try {
            html = await fetchPageHtml(fullKey, ctrl.signal);
            if (ctrl.signal.aborted || activeAbort !== ctrl) return;
        } catch (err) {
            if (activeAbort === ctrl) {
                activeAbort = null;
                if (err && err.name === 'AbortError') return;
                hideProgress();
                window.location.href = url.href;
            }
            return;
        }

        const doc = new DOMParser().parseFromString(html, 'text/html');
        const nextMain = doc.querySelector('main');
        const curMain = document.querySelector('main');
        if (!nextMain || !curMain) {
            if (activeAbort === ctrl) {
                activeAbort = null;
                hideProgress();
                window.location.href = url.href;
            }
            return;
        }

        let swapped = false;
        const applySwap = () => {
            if (swapped) return;
            swapped = true;
            if (push) {
                try {
                    window.history.replaceState(Object.assign({}, window.history.state, { scrollY: window.scrollY }), '', window.location.href);
                    window.history.pushState({ scrollY: 0 }, '', cleanPath + url.search + url.hash);
                } catch (_) {}
            }
            lastKey = fullKey;
            if (doc.body) {
                if (doc.body.classList.contains('select-none')) document.body.classList.add('select-none');
                else document.body.classList.remove('select-none');
                if (doc.body.classList.contains('bg-grid')) document.body.classList.add('bg-grid');
                else document.body.classList.remove('bg-grid');
            }
            curMain.replaceWith(nextMain);
            syncHeadSeo(doc);

            // Sync footer element if both pages have one so legal/active links stay fresh
            const curFooter = document.querySelector('footer');
            const nextFooter = doc.querySelector('footer');
            if (curFooter && nextFooter) {
                curFooter.replaceWith(nextFooter);
            }

            if (window.DevengersAuth && typeof window.DevengersAuth.closeMobileDrawer === 'function') {
                try { window.DevengersAuth.closeMobileDrawer(); } catch (_) {}
            }
            if (window.DevengersNotifications && typeof window.DevengersNotifications.closeDropdown === 'function') {
                try { window.DevengersNotifications.closeDropdown(); } catch (_) {}
            }
            if (window.DevengersAuth && typeof window.DevengersAuth.updateNavbar === 'function') {
                try { window.DevengersAuth.updateNavbar(window.DevengersAuth.currentUser); } catch (_) {}
            }
            if (window.DevengersTheme && typeof window.DevengersTheme.applyTheme === 'function') {
                try { window.DevengersTheme.applyTheme(window.DevengersTheme.getTheme()); } catch (_) {}
            }
            if (window.DevengersAuth && typeof window.DevengersAuth.applyRoleRestrictions === 'function') {
                try { window.DevengersAuth.applyRoleRestrictions(window.DevengersAuth.currentUser); } catch (_) {}
            }
            runPageBodyScripts(doc, nextMain);

            if (typeof savedScrollY === 'number') {
                window.scrollTo({ top: savedScrollY, left: 0, behavior: 'instant' });
            } else if (url.hash) {
                const targetEl = document.getElementById(url.hash.slice(1));
                if (targetEl) targetEl.scrollIntoView({ behavior: 'smooth' });
                else window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
            } else {
                window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
            }

            try {
                nextMain.setAttribute('tabindex', '-1');
                nextMain.focus({ preventScroll: true });
            } catch (_) {}
            announceRoute(document.title);

            if (typeof window.gtag === 'function') {
                window.gtag('event', 'page_view', {
                    page_path: fullKey,
                    page_location: window.location.href,
                    page_title: document.title
                });
            }
        };

        try {
            const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            if (!reduceMotion && typeof document.startViewTransition === 'function') {
                try { await document.startViewTransition(applySwap).finished; } catch (_) { if (!swapped) applySwap(); }
            } else {
                applySwap();
            }
        } finally {
            if (activeAbort === ctrl) {
                activeAbort = null;
                hideProgress();
            }
        }
    }

    const HARD_NAV_SKIP = ['/api/', '/dvg-studio-', '/o/', '/r/', '/poll/', '/post/', '/u/'];
    document.addEventListener('click', (e) => {
        if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
        if (!a || a.target === '_blank' || a.hasAttribute('download') || a.hasAttribute('data-no-spa')) return;
        let url;
        try { url = new URL(a.href, window.location.origin); } catch (_) { return; }
        if (url.origin !== window.location.origin) return;
        if (url.pathname === window.location.pathname && url.search === window.location.search) return;
        if (/\.(pdf|zip|png|jpe?g|webp|svg|css|js|json|xml|ico)$/i.test(url.pathname)) return;
        if (canSoftNav(url)) {
            e.preventDefault();
            softNavigate(url, true);
        } else if (!HARD_NAV_SKIP.some((p) => url.pathname.startsWith(p))) {
            showProgress(true);
        }
    });

    window.addEventListener('popstate', (e) => {
        if (activeAbort) { try { activeAbort.abort(); } catch (_) {} activeAbort = null; }
        const url = new URL(window.location.href);
        const nextKey = normPath(url.pathname) + url.search;
        if (nextKey === lastKey) {
            forceHideProgress();
            return; // hash-only change — let browser scroll natively
        }
        if (canSoftNav(url)) {
            const y = (e.state && typeof e.state.scrollY === 'number') ? e.state.scrollY : undefined;
            softNavigate(url, false, y);
        }
    });

    window.addEventListener('pageshow', forceHideProgress);
})();

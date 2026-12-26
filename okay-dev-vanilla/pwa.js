/**
 * Devengers App Experience Controller (Desktop + Mobile PWA):
 * 1. Branded Logo + Radial Burst Launch Screen on App Open / Fresh Session
 * 2. One-click Install Prompt Banner (Android WebAPK / Desktop Standalone App + iOS Add to Home Screen guide)
 * 3. Instant App-like Page Transitions, Hover/Touch Link Prefetching & Navigation Shimmer Bar
 */
(function () {
    const DISMISS_KEY = 'devengers_pwa_dismiss_ts';
    const SPLASH_KEY = 'devengers_splash_played_v1';
    const DISMISS_TTL_MS = 7 * 24 * 60 * 60 * 1000;

    let deferredInstallPrompt = null;
    const prefetchedUrls = new Set();

    function isStandaloneApp() {
        return (
            window.matchMedia('(display-mode: standalone)').matches ||
            window.navigator.standalone === true ||
            new URLSearchParams(window.location.search).get('source') === 'pwa'
        );
    }

    function lockPortraitInApp() {
        if (!isStandaloneApp()) return;
        try {
            if (window.screen && window.screen.orientation && typeof window.screen.orientation.lock === 'function') {
                window.screen.orientation.lock('portrait-primary').catch(() => {});
            }
        } catch (_) {}
    }

    function isIOSDevice() {
        return /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
    }

    function isMobileDevice() {
        return /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
    }

    function injectStyles() {
        if (document.getElementById('devengers-pwa-styles')) return;
        const st = document.createElement('style');
        st.id = 'devengers-pwa-styles';
        st.textContent = `
            #devengers-app-splash {
                position: fixed;
                inset: 0;
                z-index: 99999;
                background: radial-gradient(circle at 50% 42%, rgba(91, 33, 182, 0.28) 0%, #09090d 55%, #050508 100%);
                background-color: #07070b;
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                overflow: hidden;
                pointer-events: none;
                transition: opacity 0.45s cubic-bezier(0.22, 1, 0.36, 1), transform 0.45s cubic-bezier(0.22, 1, 0.36, 1);
            }
            #devengers-app-splash.splash-exit {
                opacity: 0;
                transform: scale(1.03);
            }
            .dev-burst-stage {
                position: relative;
                width: 176px;
                height: 176px;
                display: flex;
                align-items: center;
                justify-content: center;
            }
            .dev-burst-aura {
                position: absolute;
                width: 150px;
                height: 150px;
                border-radius: 9999px;
                background: radial-gradient(circle, rgba(123, 66, 246, 0.55) 0%, rgba(252, 226, 5, 0.16) 48%, transparent 74%);
                filter: blur(18px);
                opacity: 0;
                animation: devAuraPulse 0.9s cubic-bezier(0.22, 1, 0.36, 1) forwards;
            }
            .dev-burst-ring {
                position: absolute;
                inset: 14px;
                border-radius: 9999px;
                border: 1.5px solid rgba(255, 255, 255, 0.42);
                opacity: 0;
                animation: devBurstRing 0.95s cubic-bezier(0.16, 1, 0.3, 1) forwards;
            }
            .dev-burst-ring.ring-2 {
                border-color: rgba(167, 139, 250, 0.55);
                animation-delay: 0.1s;
            }
            .dev-burst-ray {
                position: absolute;
                top: 50%;
                left: 50%;
                width: 24px;
                height: 1.5px;
                margin-left: -12px;
                margin-top: -0.75px;
                border-radius: 9999px;
                background: linear-gradient(90deg, transparent, var(--ray-color, rgba(255,255,255,0.85)));
                transform: rotate(var(--ray-deg)) translateX(28px) scaleX(0.5);
                opacity: 0;
                animation: devBurstStreak 0.85s cubic-bezier(0.16, 1, 0.3, 1) 0.06s forwards;
            }
            .dev-splash-logo-wrap {
                position: relative;
                z-index: 5;
                width: 96px;
                height: 96px;
                border-radius: 24px;
                background: linear-gradient(145deg, rgba(255,255,255,0.09), rgba(255,255,255,0.02));
                border: 1px solid rgba(255, 255, 255, 0.18);
                box-shadow: 0 24px 50px rgba(0, 0, 0, 0.72), 0 0 38px rgba(123, 66, 246, 0.38);
                backdrop-filter: blur(12px);
                padding: 10px;
                display: flex;
                align-items: center;
                justify-content: center;
                animation: devLogoPop 0.65s cubic-bezier(0.22, 1, 0.36, 1) forwards;
            }
            .dev-splash-logo-wrap img {
                width: 100%;
                height: 100%;
                object-fit: contain;
                border-radius: 16px;
            }
            .dev-splash-wordmark {
                margin-top: 20px;
                font-family: 'Plus Jakarta Sans', 'Space Grotesk', system-ui, sans-serif;
                font-weight: 800;
                font-size: 16px;
                letter-spacing: 0.36em;
                padding-left: 0.36em;
                text-transform: uppercase;
                background: linear-gradient(180deg, #FFFFFF 0%, #CBD5E1 100%);
                -webkit-background-clip: text;
                background-clip: text;
                color: transparent;
                animation: devFadeUp 0.48s cubic-bezier(0.22, 1, 0.36, 1) 0.12s both;
            }
            .dev-splash-tagline {
                margin-top: 6px;
                font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                font-size: 10px;
                letter-spacing: 0.22em;
                text-transform: uppercase;
                color: rgba(148, 163, 184, 0.85);
                animation: devFadeUp 0.48s cubic-bezier(0.22, 1, 0.36, 1) 0.18s both;
            }
            .dev-splash-progress {
                margin-top: 18px;
                width: 120px;
                height: 2px;
                border-radius: 9999px;
                background: rgba(255, 255, 255, 0.1);
                overflow: hidden;
            }
            .dev-splash-progress-fill {
                height: 100%;
                width: 0%;
                background: linear-gradient(90deg, #7B42F6, #E2E8F0, #FCE205);
                animation: devFillBar 0.78s cubic-bezier(0.22, 1, 0.36, 1) forwards;
            }
            @keyframes devAuraPulse {
                0% { transform: scale(0.45); opacity: 0; }
                50% { transform: scale(1.15); opacity: 1; }
                100% { transform: scale(1.3); opacity: 0.5; }
            }
            @keyframes devBurstRing {
                0% { transform: scale(0.5); opacity: 0.85; }
                100% { transform: scale(2.1); opacity: 0; }
            }
            @keyframes devBurstStreak {
                0% { transform: rotate(var(--ray-deg)) translateX(24px) scaleX(0.4); opacity: 0; }
                30% { opacity: 0.95; }
                100% { transform: rotate(var(--ray-deg)) translateX(var(--ray-dist, 108px)) scaleX(1.15); opacity: 0; }
            }
            @keyframes devLogoPop {
                0% { transform: scale(0.82); opacity: 0; }
                100% { transform: scale(1); opacity: 1; }
            }
            @keyframes devFadeUp {
                from { opacity: 0; transform: translateY(10px); }
                to { opacity: 1; transform: translateY(0); }
            }
            @keyframes devFillBar {
                from { width: 8%; }
                to { width: 100%; }
            }

            /* Top smooth navigation shimmer bar */
            #devengers-nav-progress {
                position: fixed;
                top: 0;
                left: 0;
                height: 3px;
                width: 0%;
                z-index: 99990;
                background: linear-gradient(90deg, #7B42F6, #CDFF29, #FCE205);
                box-shadow: 0 0 10px rgba(205, 255, 41, 0.7);
                transition: width 0.25s ease, opacity 0.2s ease;
                opacity: 0;
                pointer-events: none;
            }

            /* Floating Compact Install Devengers App Pill (Non-intrusive, hides near footer) */
            #devengers-install-banner {
                position: fixed;
                bottom: 16px;
                right: 16px;
                z-index: 65;
                max-width: 280px;
                width: auto;
                background: rgba(19, 19, 26, 0.96);
                backdrop-filter: blur(10px);
                color: #ffffff;
                border: 1.5px solid #CDFF29;
                box-shadow: 0 12px 28px rgba(0, 0, 0, 0.55);
                border-radius: 9999px;
                padding: 7px 10px 7px 8px;
                display: flex;
                align-items: center;
                gap: 9px;
                font-family: 'Space Grotesk', system-ui, sans-serif;
                animation: devFadeUp 0.35s cubic-bezier(0.16, 1, 0.3, 1);
                transition: opacity 0.24s ease, transform 0.24s ease;
            }
            #devengers-install-banner.dev-inst-tucked {
                opacity: 0;
                transform: translateY(16px);
                pointer-events: none;
            }
            @media (max-width: 639px) {
                #devengers-install-banner {
                    right: 12px;
                    bottom: 12px;
                    max-width: calc(100vw - 24px);
                }
            }
            html[data-theme="peach"] #devengers-install-banner,
            body.theme-peach #devengers-install-banner {
                background: rgba(255, 255, 255, 0.96);
                color: #0f172a;
                border: 1.5px solid #0f172a;
                box-shadow: 0 12px 28px rgba(15, 23, 42, 0.16), 3px 3px 0px #7B42F6;
            }
            html[data-theme="peach"] #devengers-install-banner .dev-inst-sub,
            body.theme-peach #devengers-install-banner .dev-inst-sub {
                color: #475569 !important;
            }
            html[data-theme="peach"] #devengers-install-banner .dev-inst-close,
            body.theme-peach #devengers-install-banner .dev-inst-close {
                background: #e2e8f0 !important;
                color: #0f172a !important;
                border: 1px solid #cbd5e1 !important;
            }

            #devengers-install-modal {
                position: fixed;
                inset: 0;
                z-index: 99995;
                background: rgba(0, 0, 0, 0.78);
                backdrop-filter: blur(6px);
                display: flex;
                align-items: center;
                justify-content: center;
                padding: 16px;
            }
            #devengers-install-modal.hidden { display: none; }
        `;
        document.head.appendChild(st);
    }

    function isReferralRedirectVisit() {
        const p = window.location.pathname || '';
        const q = new URLSearchParams(window.location.search || '');
        return /^\/r\//i.test(p) || (q.has('ref') && q.get('openShare') !== '1');
    }

    function showBurstSplash() {
        if (isReferralRedirectVisit()) return;
        const alreadyPlayed = sessionStorage.getItem(SPLASH_KEY) === '1';
        const standalone = isStandaloneApp();
        if (alreadyPlayed && !standalone) return;
        // Inside standalone installed app, still only play once per fresh launch session
        if (alreadyPlayed && standalone) return;

        sessionStorage.setItem(SPLASH_KEY, '1');
        injectStyles();

        const splash = document.createElement('div');
        splash.id = 'devengers-app-splash';
        splash.setAttribute('aria-label', 'Loading Devengers App');

        const colors = ['rgba(255,255,255,0.9)', 'rgba(167,139,250,0.9)', 'rgba(252,226,5,0.8)'];
        let raysHtml = '';
        const count = 12;
        for (let i = 0; i < count; i++) {
            const deg = Math.round((360 / count) * i);
            const dist = 94 + (i % 2) * 20;
            const col = colors[i % colors.length];
            raysHtml += `<span class="dev-burst-ray" style="--ray-deg:${deg}deg;--ray-dist:${dist}px;--ray-color:${col}"></span>`;
        }

        splash.innerHTML = `
            <div class="dev-burst-stage">
                <div class="dev-burst-aura"></div>
                <div class="dev-burst-ring"></div>
                <div class="dev-burst-ring ring-2"></div>
                ${raysHtml}
                <div class="dev-splash-logo-wrap">
                    <img src="/Assets/devengers-official-logo.png" alt="Devengers Logo" onerror="this.src='/favicon.png'">
                </div>
            </div>
            <div class="dev-splash-wordmark">Devengers</div>
            <div class="dev-splash-tagline">Learn &bull; Build &bull; Lead</div>
            <div class="dev-splash-progress"><div class="dev-splash-progress-fill"></div></div>
        `;

        const mountTarget = document.body || document.documentElement;
        mountTarget.appendChild(splash);

        const dismissDelay = standalone ? 750 : 480;
        setTimeout(() => {
            splash.classList.add('splash-exit');
            setTimeout(() => splash.remove(), 340);
        }, dismissDelay);
    }

    function shouldShowInstallBanner() {
        if (isStandaloneApp() || isReferralRedirectVisit()) return false;
        try {
            const dismissedAt = Number(localStorage.getItem(DISMISS_KEY) || 0);
            if (dismissedAt && Date.now() - dismissedAt < DISMISS_TTL_MS) return false;
        } catch (_) {}
        return true;
    }

    function dismissInstallBanner() {
        const el = document.getElementById('devengers-install-banner');
        if (el) el.remove();
        try { localStorage.setItem(DISMISS_KEY, String(Date.now())); } catch (_) {}
    }

    function openInstallGuideModal(mode) {
        let modal = document.getElementById('devengers-install-modal');
        if (modal) modal.remove();

        modal = document.createElement('div');
        modal.id = 'devengers-install-modal';

        const stepsHtml = mode === 'ios'
            ? `
                <ol style="font-size:13px;line-height:1.65;color:#cbd5e1;padding-left:18px;margin:12px 0;">
                    <li>Tap the <strong>Share</strong> button (<span style="color:#CDFF29;font-weight:700;">&#8593;</span>) in Safari toolbar.</li>
                    <li>Scroll and tap <strong>Add to Home Screen</strong>.</li>
                    <li>Tap <strong>Add</strong> to install Devengers with full-screen launch &amp; logo splash!</li>
                </ol>
              `
            : `
                <ol style="font-size:13px;line-height:1.65;color:#cbd5e1;padding-left:18px;margin:12px 0;">
                    <li>Open browser menu (<strong>&#8942;</strong> on Android/Chrome or <strong>Install</strong> icon in the desktop address bar).</li>
                    <li>Select <strong>Install App</strong> / <strong>Install Devengers</strong>.</li>
                    <li>Confirm <strong>Install</strong> to launch Devengers as a standalone app on your device!</li>
                </ol>
              `;

        modal.innerHTML = `
            <div style="background:#14141c;color:#fff;border:2px solid #CDFF29;border-radius:24px;max-width:420px;width:100%;padding:24px;box-shadow:0 24px 60px rgba(0,0,0,0.8);font-family:'Space Grotesk',system-ui,sans-serif;position:relative;">
                <button type="button" id="dev-modal-x" aria-label="Close" style="position:absolute;top:14px;right:14px;width:32px;height:32px;border-radius:999px;background:rgba(255,255,255,0.1);color:#fff;font-weight:900;border:none;cursor:pointer;">&times;</button>
                <div style="display:flex;align-items:center;gap:12px;margin-bottom:10px;">
                    <img src="/Assets/app/icon-192.png?v=2" alt="Devengers App" style="width:48px;height:48px;border-radius:14px;border:2px solid #7B42F6;">
                    <div>
                        <div style="font-size:11px;font-family:monospace;color:#CDFF29;font-weight:800;text-transform:uppercase;">Devengers App</div>
                        <h3 style="margin:0;font-size:18px;font-weight:900;">Install on ${isMobileDevice() ? 'Mobile' : 'Laptop / Desktop'}</h3>
                    </div>
                </div>
                ${stepsHtml}
                <button type="button" id="dev-modal-ok" style="width:100%;margin-top:8px;padding:11px 16px;border-radius:999px;background:#CDFF29;color:#000;font-weight:900;font-size:12px;text-transform:uppercase;letter-spacing:0.06em;border:2px solid #000;cursor:pointer;">
                    Got It
                </button>
            </div>
        `;
        document.body.appendChild(modal);
        modal.addEventListener('click', (e) => { if (e.target === modal) modal.remove(); });
        document.getElementById('dev-modal-x').onclick = () => modal.remove();
        document.getElementById('dev-modal-ok').onclick = () => modal.remove();
    }

    async function promptInstallApp() {
        if (deferredInstallPrompt) {
            try {
                deferredInstallPrompt.prompt();
                const choice = await deferredInstallPrompt.userChoice;
                if (choice && choice.outcome === 'accepted') {
                    deferredInstallPrompt = null;
                    const banner = document.getElementById('devengers-install-banner');
                    if (banner) banner.remove();
                }
                return;
            } catch (_) {}
        }
        if (isIOSDevice()) {
            openInstallGuideModal('ios');
        } else {
            openInstallGuideModal('browser');
        }
    }

    function renderInstallBanner() {
        if (!shouldShowInstallBanner()) return;
        // Only show floating prompt on primary hub/app entry pages so legal/contact/content pages never get covered
        const p = (window.location.pathname || '/').replace(/\.html$/i, '').toLowerCase();
        const allowedFloatingPages = new Set(['', '/', '/index', '/events', '/dsa']);
        if (!allowedFloatingPages.has(p)) return;
        if (document.getElementById('devengers-install-banner')) return;
        injectStyles();

        const banner = document.createElement('div');
        banner.id = 'devengers-install-banner';
        banner.innerHTML = `
            <img src="/Assets/app/icon-192.png?v=2" alt="Devengers App" onerror="this.src='/favicon.png'"
                 style="width:34px;height:34px;border-radius:9999px;border:1.5px solid #7B42F6;flex-shrink:0;object-fit:cover;">
            <div style="min-width:0;flex:1;">
                <div style="font-size:12px;font-weight:900;line-height:1.15;white-space:nowrap;">Devengers App</div>
                <div class="dev-inst-sub" style="font-size:10px;color:#94a3b8;line-height:1.2;white-space:nowrap;">Fast access &amp; offline</div>
            </div>
            <button type="button" id="dev-install-cta"
                    style="padding:6px 11px;border-radius:999px;background:#CDFF29;color:#000;border:1.5px solid #000;font-weight:900;font-size:10px;text-transform:uppercase;letter-spacing:0.04em;cursor:pointer;white-space:nowrap;flex-shrink:0;">
                Install
            </button>
            <button type="button" id="dev-install-close" class="dev-inst-close" aria-label="Dismiss install prompt"
                    style="width:24px;height:24px;border-radius:999px;background:rgba(255,255,255,0.14);color:#f8fafc;border:none;font-weight:900;font-size:14px;line-height:1;cursor:pointer;flex-shrink:0;display:flex;align-items:center;justify-content:center;">
                &times;
            </button>
        `;
        document.body.appendChild(banner);

        document.getElementById('dev-install-cta').onclick = promptInstallApp;
        document.getElementById('dev-install-close').onclick = dismissInstallBanner;

        // Auto-tuck whenever scrolled near footer or cards at page bottom so content/legal links are never obscured
        const updateOverlapTuck = () => {
            const b = document.getElementById('devengers-install-banner');
            if (!b) return;
            const footer = document.getElementById('site-footer') || document.querySelector('footer');
            const nearFooter = footer ? (footer.getBoundingClientRect().top < window.innerHeight - 16) : false;
            const nearBottom = (window.scrollY + window.innerHeight) >= (document.documentElement.scrollHeight - 260);
            b.classList.toggle('dev-inst-tucked', nearFooter || nearBottom);
        };
        window.addEventListener('scroll', updateOverlapTuck, { passive: true });
        updateOverlapTuck();
    }

    function setupSmoothAppNavigation() {
        injectStyles();
        const bar = document.createElement('div');
        bar.id = 'devengers-nav-progress';
        (document.body || document.documentElement).appendChild(bar);

        let navTimer = null;
        function resetBar() {
            clearTimeout(navTimer);
            bar.style.width = '100%';
            setTimeout(() => { bar.style.opacity = '0'; bar.style.width = '0%'; }, 180);
        }

        function prefetchLink(el) {
            if (!el || el.tagName !== 'A' || el.hasAttribute('download') || el.hasAttribute('data-no-prefetch')) return;
            const href = el.getAttribute('href');
            if (!href || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:')) return;
            try {
                const url = new URL(href, window.location.origin);
                if (url.origin !== window.location.origin) return;
                if (document.querySelector('meta[name="devengers-admin-guard"]')) return;
                if (/^\/(api\/|admin-|dvg-studio-|o\/|r\/|login|register|settings|logout)/.test(url.pathname)) return;
                if (/\.(pdf|zip|png|jpe?g|webp|svg|css|js|json|xml|ico)$/i.test(url.pathname)) return;
                if (prefetchedUrls.has(url.href)) return;
                prefetchedUrls.add(url.href);
                const link = document.createElement('link');
                link.rel = 'prefetch';
                link.href = url.href;
                document.head.appendChild(link);
            } catch (_) {}
        }

        document.addEventListener('pointerover', (e) => {
            if (e.pointerType !== 'mouse') return;
            const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
            if (a) prefetchLink(a);
        }, { passive: true });

        document.addEventListener('click', (e) => {
            // Skip clicks already intercepted by the in-place SPA router (auth.js)
            if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
            if (!a || a.target === '_blank' || a.hasAttribute('download') || a.hasAttribute('data-no-spa')) return;
            const href = a.getAttribute('href');
            if (!href || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:')) return;
            try {
                const url = new URL(href, window.location.origin);
                if (url.origin === window.location.origin && url.pathname !== window.location.pathname) {
                    if (/^\/(api\/|admin-|dvg-studio-|o\/|r\/|poll\/|post\/|u\/)/.test(url.pathname)) return;
                    if (/\.(pdf|zip|png|jpe?g|webp|svg|css|js|json|xml|ico)$/i.test(url.pathname)) return;
                    clearTimeout(navTimer);
                    bar.style.opacity = '1';
                    bar.style.width = '78%';
                    navTimer = setTimeout(resetBar, 8000);
                }
            } catch (_) {}
        });

        window.addEventListener('pageshow', resetBar);
    }

    function registerServiceWorker() {
        if ('serviceWorker' in navigator) {
            navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
        }
    }

    window.addEventListener('beforeinstallprompt', (e) => {
        e.preventDefault();
        deferredInstallPrompt = e;
        renderInstallBanner();
    });

    window.addEventListener('appinstalled', () => {
        deferredInstallPrompt = null;
        const banner = document.getElementById('devengers-install-banner');
        if (banner) banner.remove();
        try { localStorage.removeItem(DISMISS_KEY); } catch (_) {}
    });

    window.DevengersApp = {
        promptInstall: promptInstallApp,
        isStandalone: isStandaloneApp,
        playBurst: () => {
            try { sessionStorage.removeItem(SPLASH_KEY); } catch (_) {}
            showBurstSplash();
        }
    };

    function setupHorizontalScrollCues() {
        const SELECTOR = [
            '.carousel-track',
            '#prev-events-container',
            '#topic-pills-bar',
            '#my-opportunities-grid',
            '#hub-pyqs-grid',
            '#hub-courses-grid',
            '#featured-events-list',
            '#courses-grid',
            '#papers-grid',
            '#curriculum-cards-grid',
            '#community-projects-grid',
            '.mobile-chips-scroll',
            'div:has(> #year-btn-1)'
        ].join(',');

        const cueMap = new WeakMap();

        function attachCue(el) {
            return; // Disabled global "SCROLL >>>" cue row (caused blank space on mobile)
            const parent = el.parentElement;
            if (!parent) return;
            const pStyle = window.getComputedStyle(parent);
            if (pStyle.display === 'grid' || (pStyle.display === 'flex' && pStyle.flexDirection === 'row')) {
                return;
            }

            const row = document.createElement('div');
            row.className = 'dev-hscroll-cue-row is-hidden';

            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'dev-hscroll-cue';
            btn.setAttribute('aria-label', 'Scroll right for more items');
            btn.innerHTML = `
                <span class="dev-hscroll-label">Scroll</span>
                <svg class="dev-hscroll-svg" width="24" height="14" viewBox="0 0 24 14" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
                    <path class="chev c1" d="M2 2.5L6.5 7L2 11.5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
                    <path class="chev c2" d="M9 2.5L13.5 7L9 11.5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
                    <path class="chev c3" d="M16 2.5L20.5 7L16 11.5" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
            `;
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                const step = Math.max(210, Math.round(el.clientWidth * 0.72));
                el.scrollBy({ left: step, behavior: 'smooth' });
            });
            row.appendChild(btn);
            el.insertAdjacentElement('afterend', row);

            const updateVisibility = () => {
                if (!el.isConnected) {
                    row.remove();
                    return;
                }
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden' || el.clientWidth === 0) {
                    row.classList.add('is-hidden');
                    return;
                }
                const ox = style.overflowX;
                const isScrollable = ox === 'auto' || ox === 'scroll';
                const maxScroll = el.scrollWidth - el.clientWidth;
                if (!isScrollable || maxScroll <= 18 || el.scrollLeft >= maxScroll - 14) {
                    row.classList.add('is-hidden');
                } else {
                    row.classList.remove('is-hidden');
                }
            };

            el.addEventListener('scroll', updateVisibility, { passive: true });
            cueMap.set(el, { row, update: updateVisibility });
        }

        function refreshAllCues() {
            let targets = [];
            try {
                targets = Array.from(document.querySelectorAll(SELECTOR));
            } catch (_) {
                targets = Array.from(document.querySelectorAll('.carousel-track, #prev-events-container, #topic-pills-bar, #my-opportunities-grid, #hub-pyqs-grid, #hub-courses-grid, #featured-events-list, #courses-grid, #papers-grid, #curriculum-cards-grid, #community-projects-grid, .mobile-chips-scroll'));
            }
            targets.forEach((el) => {
                attachCue(el);
                const meta = cueMap.get(el);
                if (meta) meta.update();
            });
        }

        let debounceTimer = null;
        const scheduleRefresh = () => {
            if (debounceTimer) clearTimeout(debounceTimer);
            debounceTimer = setTimeout(refreshAllCues, 140);
        };

        window.addEventListener('resize', scheduleRefresh, { passive: true });
        if (typeof MutationObserver !== 'undefined' && document.body) {
            const mo = new MutationObserver(scheduleRefresh);
            mo.observe(document.body, { childList: true, subtree: true });
        }
        refreshAllCues();
        setTimeout(refreshAllCues, 450);
        setTimeout(refreshAllCues, 1400);
    }

    lockPortraitInApp();
    registerServiceWorker();

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => {
            lockPortraitInApp();
            showBurstSplash();
            setupSmoothAppNavigation();
            setupHorizontalScrollCues();
            setTimeout(renderInstallBanner, 1200);
        });
    } else {
        lockPortraitInApp();
        showBurstSplash();
        setupSmoothAppNavigation();
        setupHorizontalScrollCues();
        setTimeout(renderInstallBanner, 1200);
    }
})();

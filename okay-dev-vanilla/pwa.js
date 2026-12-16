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
                background: radial-gradient(circle at 50% 45%, #23144d 0%, #0a0a0f 65%, #050507 100%);
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                overflow: hidden;
                transition: opacity 0.42s cubic-bezier(0.16, 1, 0.3, 1), transform 0.42s cubic-bezier(0.16, 1, 0.3, 1);
            }
            #devengers-app-splash.splash-exit {
                opacity: 0;
                transform: scale(1.06);
                pointer-events: none;
            }
            .dev-burst-stage {
                position: relative;
                width: 170px;
                height: 170px;
                display: flex;
                align-items: center;
                justify-content: center;
            }
            .dev-burst-ring {
                position: absolute;
                inset: 0;
                border-radius: 9999px;
                border: 3px solid #CDFF29;
                opacity: 0;
                animation: devBurstRing 1.05s cubic-bezier(0.16, 1, 0.3, 1) forwards;
            }
            .dev-burst-ring.ring-2 {
                border-color: #7B42F6;
                animation-delay: 0.12s;
            }
            .dev-burst-ray {
                position: absolute;
                top: 50%;
                left: 50%;
                width: 10px;
                height: 10px;
                margin-left: -5px;
                margin-top: -5px;
                border-radius: 9999px;
                background: var(--ray-color, #CDFF29);
                box-shadow: 0 0 14px var(--ray-color, #CDFF29);
                transform: rotate(var(--ray-deg)) translateX(0px) scale(0.3);
                opacity: 0;
                animation: devBurstParticle 0.9s cubic-bezier(0.16, 1, 0.3, 1) 0.08s forwards;
            }
            .dev-splash-logo-wrap {
                position: relative;
                z-index: 5;
                width: 108px;
                height: 108px;
                border-radius: 26px;
                background: #14141c;
                border: 3px solid #CDFF29;
                box-shadow: 0 0 42px rgba(123, 66, 246, 0.75), 0 0 18px rgba(205, 255, 41, 0.35);
                padding: 10px;
                display: flex;
                align-items: center;
                justify-content: center;
                animation: devLogoPop 0.7s cubic-bezier(0.34, 1.56, 0.64, 1) forwards;
            }
            .dev-splash-logo-wrap img {
                width: 100%;
                height: 100%;
                object-fit: contain;
                border-radius: 16px;
            }
            .dev-splash-wordmark {
                margin-top: 18px;
                font-family: 'Space Grotesk', system-ui, sans-serif;
                font-weight: 900;
                font-size: 28px;
                letter-spacing: -0.02em;
                text-transform: uppercase;
                color: #CDFF29;
                -webkit-text-stroke: 1.5px #000;
                text-shadow: 3px 3px 0px #000;
                animation: devFadeUp 0.5s ease 0.15s both;
            }
            .dev-splash-progress {
                margin-top: 16px;
                width: 160px;
                height: 4px;
                border-radius: 9999px;
                background: rgba(255, 255, 255, 0.12);
                overflow: hidden;
            }
            .dev-splash-progress-fill {
                height: 100%;
                width: 0%;
                background: linear-gradient(90deg, #7B42F6, #CDFF29, #FCE205);
                animation: devFillBar 0.88s cubic-bezier(0.16, 1, 0.3, 1) forwards;
            }
            @keyframes devBurstRing {
                0% { transform: scale(0.35); opacity: 0.95; border-width: 5px; }
                100% { transform: scale(2.35); opacity: 0; border-width: 1px; }
            }
            @keyframes devBurstParticle {
                0% { transform: rotate(var(--ray-deg)) translateX(12px) scale(0.4); opacity: 1; }
                60% { opacity: 1; }
                100% { transform: rotate(var(--ray-deg)) translateX(var(--ray-dist, 125px)) scale(0.1); opacity: 0; }
            }
            @keyframes devLogoPop {
                0% { transform: scale(0.35) rotate(-8deg); opacity: 0; }
                70% { transform: scale(1.08) rotate(2deg); opacity: 1; }
                100% { transform: scale(1) rotate(0deg); opacity: 1; }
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

            /* Floating Install Devengers App Card */
            #devengers-install-banner {
                position: fixed;
                bottom: 16px;
                right: 16px;
                z-index: 70;
                max-width: 365px;
                width: calc(100vw - 24px);
                background: #13131a;
                color: #ffffff;
                border: 2px solid #000000;
                box-shadow: 0 16px 40px rgba(0, 0, 0, 0.55), 4px 4px 0px #CDFF29;
                border-radius: 20px;
                padding: 12px 14px;
                display: flex;
                align-items: center;
                gap: 12px;
                font-family: 'Space Grotesk', system-ui, sans-serif;
                animation: devFadeUp 0.35s cubic-bezier(0.16, 1, 0.3, 1);
            }
            @media (max-width: 639px) {
                #devengers-install-banner {
                    left: 12px;
                    right: 12px;
                    bottom: 12px;
                    width: auto;
                    max-width: none;
                }
            }
            html[data-theme="peach"] #devengers-install-banner {
                background: #ffffff;
                color: #0f172a;
                border: 2px solid #0f172a;
                box-shadow: 0 14px 36px rgba(15, 23, 42, 0.16), 4px 4px 0px #7B42F6;
            }
            html[data-theme="peach"] #devengers-install-banner .dev-inst-sub {
                color: #475569;
            }
            html[data-theme="peach"] #devengers-install-banner .dev-inst-close {
                background: #f1f5f9;
                color: #334155;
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

    function showBurstSplash() {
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

        const colors = ['#CDFF29', '#7B42F6', '#FCE205', '#38BDF8', '#FFFFFF'];
        let raysHtml = '';
        const count = 16;
        for (let i = 0; i < count; i++) {
            const deg = Math.round((360 / count) * i);
            const dist = 105 + (i % 3) * 26;
            const col = colors[i % colors.length];
            raysHtml += `<span class="dev-burst-ray" style="--ray-deg:${deg}deg;--ray-dist:${dist}px;--ray-color:${col}"></span>`;
        }

        splash.innerHTML = `
            <div class="dev-burst-stage">
                <div class="dev-burst-ring"></div>
                <div class="dev-burst-ring ring-2"></div>
                ${raysHtml}
                <div class="dev-splash-logo-wrap">
                    <img src="/Assest/app/icon-192.png" alt="Devengers Logo" onerror="this.src='/favicon.png'">
                </div>
            </div>
            <div class="dev-splash-wordmark">DEVENGERS</div>
            <div class="dev-splash-progress"><div class="dev-splash-progress-fill"></div></div>
        `;

        const mountTarget = document.body || document.documentElement;
        mountTarget.appendChild(splash);

        const dismissDelay = standalone ? 1050 : 780;
        setTimeout(() => {
            splash.classList.add('splash-exit');
            setTimeout(() => splash.remove(), 440);
        }, dismissDelay);
    }

    function shouldShowInstallBanner() {
        if (isStandaloneApp()) return false;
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
                    <img src="/Assest/app/icon-192.png" alt="Devengers App" style="width:48px;height:48px;border-radius:14px;border:2px solid #7B42F6;">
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
        if (document.getElementById('devengers-install-banner')) return;
        injectStyles();

        const banner = document.createElement('div');
        banner.id = 'devengers-install-banner';
        banner.innerHTML = `
            <img src="/Assest/app/icon-192.png" alt="Devengers App" onerror="this.src='/favicon.png'"
                 style="width:42px;height:42px;border-radius:12px;border:1.5px solid #7B42F6;flex-shrink:0;object-fit:cover;">
            <div style="min-width:0;flex:1;">
                <div style="font-size:13px;font-weight:900;line-height:1.2;">Install Devengers App</div>
                <div class="dev-inst-sub" style="font-size:11px;color:#94a3b8;line-height:1.3;margin-top:2px;">Smooth app for phone &amp; laptop</div>
            </div>
            <button type="button" id="dev-install-cta"
                    style="padding:8px 13px;border-radius:999px;background:#CDFF29;color:#000;border:2px solid #000;font-weight:900;font-size:11px;text-transform:uppercase;letter-spacing:0.04em;cursor:pointer;white-space:nowrap;flex-shrink:0;">
                Install
            </button>
            <button type="button" id="dev-install-close" class="dev-inst-close" aria-label="Dismiss"
                    style="width:26px;height:26px;border-radius:999px;background:rgba(255,255,255,0.1);color:#cbd5e1;border:none;font-weight:900;font-size:14px;cursor:pointer;flex-shrink:0;display:flex;align-items:center;justify-content:center;">
                &times;
            </button>
        `;
        document.body.appendChild(banner);

        document.getElementById('dev-install-cta').onclick = promptInstallApp;
        document.getElementById('dev-install-close').onclick = dismissInstallBanner;
    }

    function setupSmoothAppNavigation() {
        injectStyles();
        const bar = document.createElement('div');
        bar.id = 'devengers-nav-progress';
        (document.body || document.documentElement).appendChild(bar);

        function prefetchLink(el) {
            if (!el || el.tagName !== 'A') return;
            const href = el.getAttribute('href');
            if (!href || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:')) return;
            try {
                const url = new URL(href, window.location.origin);
                if (url.origin !== window.location.origin) return;
                if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/admin-')) return;
                if (prefetchedUrls.has(url.href)) return;
                prefetchedUrls.add(url.href);
                const link = document.createElement('link');
                link.rel = 'prefetch';
                link.href = url.href;
                document.head.appendChild(link);
            } catch (_) {}
        }

        document.addEventListener('pointerover', (e) => {
            const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
            if (a) prefetchLink(a);
        }, { passive: true });

        document.addEventListener('touchstart', (e) => {
            const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
            if (a) prefetchLink(a);
        }, { passive: true });

        document.addEventListener('click', (e) => {
            const a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
            if (!a || a.target === '_blank' || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            const href = a.getAttribute('href');
            if (!href || href.startsWith('#') || href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:')) return;
            try {
                const url = new URL(href, window.location.origin);
                if (url.origin === window.location.origin && url.pathname !== window.location.pathname) {
                    bar.style.opacity = '1';
                    bar.style.width = '78%';
                }
            } catch (_) {}
        });

        window.addEventListener('pageshow', () => {
            bar.style.width = '100%';
            setTimeout(() => { bar.style.opacity = '0'; bar.style.width = '0%'; }, 180);
        });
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

    registerServiceWorker();

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => {
            showBurstSplash();
            setupSmoothAppNavigation();
            setTimeout(renderInstallBanner, 1200);
        });
    } else {
        showBurstSplash();
        setupSmoothAppNavigation();
        setTimeout(renderInstallBanner, 1200);
    }
})();

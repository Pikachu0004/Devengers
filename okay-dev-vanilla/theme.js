/**
 * Devengers Global Theme Controller: Dark Obsidian <-> Peach Cream Eye Comfort
 */
(function() {
    const THEME_STORAGE_KEY = 'devengers_theme';

    // Apply saved theme immediately to prevent flashing
    function initTheme() {
        const savedTheme = localStorage.getItem(THEME_STORAGE_KEY) || 'dark';
        applyTheme(savedTheme);
    }

    function applyTheme(theme) {
        const root = document.documentElement;
        const body = document.body;
        if (theme === 'peach') {
            root.setAttribute('data-theme', 'peach');
            root.classList.add('theme-peach');
            if (body) {
                body.setAttribute('data-theme', 'peach');
                body.classList.add('theme-peach');
            }
        } else {
            root.removeAttribute('data-theme');
            root.classList.remove('theme-peach');
            if (body) {
                body.removeAttribute('data-theme');
                body.classList.remove('theme-peach');
            }
        }
        // Sync browser/mobile status bar seamlessly with active theme (no purple border/strip!)
        const tcMeta = document.querySelector('meta[name="theme-color"]');
        if (tcMeta) {
            tcMeta.setAttribute('content', theme === 'peach' ? '#FBF9F5' : '#0b0b0b');
        }
        updateToggleButtons(theme);
    }

    function toggleTheme() {
        const current = localStorage.getItem(THEME_STORAGE_KEY) || 'dark';
        const nextTheme = current === 'peach' ? 'dark' : 'peach';
        localStorage.setItem(THEME_STORAGE_KEY, nextTheme);
        applyTheme(nextTheme);
        return nextTheme;
    }

    const SUN_TRACK_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" class="w-4 h-4"><circle cx="12" cy="12" r="4.5" fill="#FBBF24"/><g stroke="#FBBF24" stroke-width="2.2" stroke-linecap="round"><line x1="12" y1="2.2" x2="12" y2="4.6"/><line x1="12" y1="19.4" x2="12" y2="21.8"/><line x1="2.2" y1="12" x2="4.6" y2="12"/><line x1="19.4" y1="12" x2="21.8" y2="12"/><line x1="5.07" y1="5.07" x2="6.77" y2="6.77"/><line x1="17.23" y1="17.23" x2="18.93" y2="18.93"/><line x1="18.93" y1="5.07" x2="17.23" y2="6.77"/><line x1="6.77" y1="17.23" x2="5.07" y2="18.93"/></g></svg>';
    const MOON_TRACK_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true" class="w-4 h-4"><path d="M19.8 14.4A7.6 7.6 0 0 1 9.6 4.2a7.8 7.8 0 1 0 10.2 10.2z" fill="#FBBF24"/><polygon points="16.5,4.2 17.3,6.3 19.5,6.5 17.8,7.9 18.3,10.1 16.5,8.9 14.7,10.1 15.2,7.9 13.5,6.5 15.7,6.3" fill="#FBBF24"/></svg>';

    function ensureTactileTrackMarkup(btn) {
        if (!btn.querySelector('.toggle-icon-sun')) {
            const sunSpan = document.createElement('span');
            sunSpan.className = 'toggle-icon-sun';
            sunSpan.innerHTML = SUN_TRACK_SVG;
            btn.insertBefore(sunSpan, btn.firstChild);
        }
        if (!btn.querySelector('.toggle-icon-moon')) {
            const moonSpan = document.createElement('span');
            moonSpan.className = 'toggle-icon-moon';
            moonSpan.innerHTML = MOON_TRACK_SVG;
            btn.appendChild(moonSpan);
        }
        const thumb = btn.querySelector('.toggle-thumb');
        if (thumb && thumb.innerHTML !== '') {
            thumb.innerHTML = '';
        }
    }

    function updateToggleButtons(theme) {
        const toggles = document.querySelectorAll('.theme-toggle-btn');
        toggles.forEach(btn => {
            ensureTactileTrackMarkup(btn);
            const isPeach = theme === 'peach';
            btn.setAttribute('aria-pressed', isPeach ? 'true' : 'false');
            btn.setAttribute('title', isPeach ? 'Switch to Dark Dotted Mode' : 'Switch to Bright Mode');
            
            const thumb = btn.querySelector('.toggle-thumb');
            if (thumb) {
                thumb.style.transform = '';
                thumb.innerHTML = '';
            }
            if (isPeach) {
                btn.classList.add('is-warm');
                btn.classList.remove('is-dark');
            } else {
                btn.classList.remove('is-warm');
                btn.classList.add('is-dark');
            }
        });
    }

    // Expose global controller
    window.DevengersTheme = {
        getTheme: () => localStorage.getItem(THEME_STORAGE_KEY) || 'dark',
        setTheme: (t) => { localStorage.setItem(THEME_STORAGE_KEY, t); applyTheme(t); },
        toggleTheme: toggleTheme,
        applyTheme: applyTheme
    };

    // Run immediately
    initTheme();

    document.addEventListener('DOMContentLoaded', () => {
        const current = localStorage.getItem(THEME_STORAGE_KEY) || 'dark';
        applyTheme(current);
    });
})();

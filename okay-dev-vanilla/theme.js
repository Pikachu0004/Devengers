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
        updateToggleButtons(theme);
    }

    function toggleTheme() {
        const current = localStorage.getItem(THEME_STORAGE_KEY) || 'dark';
        const nextTheme = current === 'peach' ? 'dark' : 'peach';
        localStorage.setItem(THEME_STORAGE_KEY, nextTheme);
        applyTheme(nextTheme);
        return nextTheme;
    }

    const CYBER_ECLIPSE_SVG = '<svg viewBox="0 0 24 24" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11.5" cy="12.5" r="6.5" fill="currentColor" fill-opacity="0.18"/><path d="M15.5 7.2A6.5 6.5 0 0 1 7.2 15.5"/><path d="M18.5 3.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z" fill="currentColor" stroke="none"/></svg>';
    const SOLAR_COMPASS_SVG = '<svg viewBox="0 0 24 24" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 14.4 7.8 20.5 6.5 16.6 11.5 22 14 16 15.5 17 21.5 12 17.5 7 21.5 8 15.5 2 14 7.4 11.5 3.5 6.5 9.6 7.8 12 2" fill="currentColor" fill-opacity="0.22"/><circle cx="12" cy="12.2" r="2.6" fill="currentColor"/></svg>';

    function updateToggleButtons(theme) {
        const toggles = document.querySelectorAll('.theme-toggle-btn');
        toggles.forEach(btn => {
            const isPeach = theme === 'peach';
            btn.setAttribute('aria-pressed', isPeach ? 'true' : 'false');
            btn.setAttribute('title', isPeach ? 'Switch to Dark Dotted Mode' : 'Switch to Bright Mode');
            
            const thumb = btn.querySelector('.toggle-thumb');
            if (thumb) {
                if (isPeach) {
                    thumb.style.transform = 'translateX(24px)';
                    thumb.innerHTML = SOLAR_COMPASS_SVG;
                    btn.classList.add('is-warm');
                    btn.classList.remove('is-dark');
                } else {
                    thumb.style.transform = 'translateX(0px)';
                    thumb.innerHTML = CYBER_ECLIPSE_SVG;
                    btn.classList.remove('is-warm');
                    btn.classList.add('is-dark');
                }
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

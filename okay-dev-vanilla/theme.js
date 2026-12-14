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

    const MOON_STAR_SVG = '<svg viewBox="0 0 24 24" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5a7 7 0 1 0 11 11z" fill="currentColor" fill-opacity="0.2"/><path d="M18.5 4.5v3M17 6h3"/></svg>';
    const SUN_PRISM_SVG = '<svg viewBox="0 0 24 24" class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4" fill="currentColor" fill-opacity="0.22"/><path d="M12 2.5v2.2M12 19.3v2.2M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.9 19.1l1.6-1.6M17.5 6.5l1.6-1.6"/></svg>';

    function updateToggleButtons(theme) {
        const toggles = document.querySelectorAll('.theme-toggle-btn');
        toggles.forEach(btn => {
            const isPeach = theme === 'peach';
            btn.setAttribute('aria-pressed', isPeach ? 'true' : 'false');
            btn.setAttribute('title', isPeach ? 'Switch to Midnight Obsidian Theme' : 'Switch to Warm Eye-Comfort Theme');
            
            const thumb = btn.querySelector('.toggle-thumb');
            if (thumb) {
                if (isPeach) {
                    thumb.style.transform = 'translateX(24px)';
                    thumb.innerHTML = SUN_PRISM_SVG;
                    btn.classList.add('is-warm');
                    btn.classList.remove('is-dark');
                } else {
                    thumb.style.transform = 'translateX(0px)';
                    thumb.innerHTML = MOON_STAR_SVG;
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

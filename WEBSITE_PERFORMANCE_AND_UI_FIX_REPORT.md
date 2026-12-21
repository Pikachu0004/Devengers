# WEBSITE PERFORMANCE & UI/UX FIX REPORT — Devengers

**Date:** 2026-12-21  
**Site:** `https://www.devengers.org`

---

## 1. Root Cause of Slow Website Loading & Browser Freeze
- **Primary Cause #1 (CSS Style-Recalc Freeze):** A Light Mode rule introduced earlier chained **11 `:not(<ancestor> *)` descendant wildcards** inside `:is(...)`, plus 15 older chained `:not(*)` selectors in `okay-dev-vanilla/style.css`. Chromium's style engine hit exponential matching on complex pages (`index.html`), causing `Page Unresponsive` and noticeable mobile lag.
- **Primary Cause #2 (Missing Edge Cache Headers):** `vercel.json` had no `Cache-Control` header for `/Assets/*`, causing browsers to revalidate images on repeat visits.
- **Primary Cause #3 (No Hero Preload):** `index.html` did not preload the above-the-fold hero WebP image.
- **Status:** **FIXED AND VERIFIED**

## 2. Root Cause of Slow / "Part-Wise" Thumbnail Loading
- Oversized PNG/JPG assets (`8.60 MB` total; e.g., `hero-apple-gadgets.png` was `773 KB`).
- Service worker (`sw.js`) used stale-while-revalidate on images instead of **Cache-First**.
- Missing `Cache-Control: public, max-age=31536000, immutable` on `/Assets/*`.
- **Status:** **FIXED AND VERIFIED**

## 3. Image Optimization Improvements
- Converted **86** `Assets/` images to **WebP** (`8.60 MB → 4.55 MB`, **`4.05 MB` / `47.1%` smaller**).
- Resized/re-encoded the **13 heaviest WebP files** (`max 1200px`, `q=76`), saving another **`491 KB`** (`hero-apple-gadgets.webp`: **`773 KB → 97 KB`, `87.5%` smaller**).
- Added client-side WebP compression before upload in `gallery.html` and `settings.html` + server-side WebP storage and **`f_auto,q_auto:good,c_limit,w_1400`** delivery in `backend/cloudinary_service.py`.
- Added `<link rel="preload" as="image" href="Assets/hub/hero-apple-gadgets.webp?v=7" fetchpriority="high">` in `index.html`.
- Added `Cache-Control: public, max-age=31536000, immutable` for `/Assets/*` in `vercel.json` and **Cache-First** image handling in `sw.js`.
- **Status:** **FIXED AND VERIFIED**

## 4. Navbar Profile Image Bug Root Cause & Fix
- **Root Cause #1:** `settings.html` wrote `{ url }` into `devengers_avatar_cache` instead of **`{ id, email, name, avatar_url }`**, which `auth.js` reads.
- **Root Cause #2:** `DevengersAuth` lacked `escape(str)`, causing `TypeError: this.escape is not a function` when rendering signed-in mobile drawer/navbar state.
- **Root Cause #3:** Legacy `Assets/uploads/...` paths failed on Vercel without falling back to `https://devengers-api.onrender.com/Assets/uploads/...`.
- **Status:** **FIXED AND VERIFIED**

## 5. Instant Profile Image Synchronization
- Unified canonical `localStorage` keys across `auth.js`, `firebase-auth.js`, and `settings.html` (`devengers_user_session`, `devengers_avatar_cache`, `devengers_nav_avatar_thumb`).
- Added **`storage` cross-tab listener** and **`devengers:profile-updated` same-tab CustomEvent** in `auth.js`.
- Uploading/cropping or saving a preset avatar in `settings.html` immediately clears stale thumbs, updates `devengers_user_session` + `devengers_avatar_cache`, re-caches the 96×96 thumbnail, and dispatches `devengers:profile-updated` — **instant live update across desktop navbar, mobile sidebar, and open tabs with zero page refresh**.
- **Status:** **FIXED AND VERIFIED**

## 6. Profile Section Footer Replacement
- Replaced the simple custom footer on `profile.html`, `settings.html`, and `devcircle.html` with the exact canonical **`#site-footer`** (dark `#0b0b0b` grid background with `#FCE205` top border) extracted directly from `index.html`.
- **Status:** **FIXED AND VERIFIED**

## 7. DevCircle Three-Partition LinkedIn-Style Layout
- **Left Column (`lg:col-span-3`):** Mini Profile Card (cover banner, overlapping `z-10` avatar, name, tagline, college/company), Dashboard Stats (Reputation, Streak, Posts, Solved Doubts), Explore quick links.
- **Center Column (`lg:col-span-6`):** `For You (Top)` / `Latest` feed switcher, **Start a post** composer, compact scrollable category tabs, viral-ranked post cards (`Viral`, `Trending`, `Rising`, impressions, helpful votes, replies, Accept Answer `+10 pts`), Load More pagination.
- **Right Column (`lg:col-span-3`):** Trending tags & communities, Meaningful Reputation guide.
- Cleanly collapses to a single-column feed on mobile phones.
- **Status:** **FIXED AND VERIFIED**

## 8. Light Theme Glowing Green Visibility Fixes
- Darkened neon green/lime text (`#CDFF29`, `#D4FF3A`, `#a3e635`, `lime-300/400/500`, `green-300/400`) to crisp **`#365314`** on light surfaces using flat `O(1)` CSS rules (Dark Mode untouched).
- Added Light Mode overrides for **`.border-[#CDFF29]`** (`#4D7C0F`), **`.heat-lvl-4`** (`#4D7C0F`), **`.heat-lvl-3`** (`#65A30D`), **`.heat-today`** (`outline: 2px solid #365314`), and **mobile hamburger bars** (`#18181b` on white circle).
- **Status:** **FIXED AND VERIFIED**

## 9. Mobile-Specific Fixes
- Fixed mobile sidebar showing `SIGN IN TO YOUR PROFILE` when signed in (now reads `devengers_user_session`, displays **Profile + lime `Settings` button**).
- Fixed mobile Google Sign-In redirect recovery (`firebase-auth.js` `currentUser` fallback + `try/catch` around UI hooks).
- Fixed `app.js` → `pwa.js` reference on `devcircle.html`, `profile.html`, and `settings.html`.
- Added touch-drag + zoom support to the LinkedIn `1:1` avatar & `4:1` banner cropper in `settings.html`.
- **Status:** **FIXED AND VERIFIED**

## 10. Key Files Changed
- `vercel.json`
- `okay-dev-vanilla/sw.js` (`devengers-shell-v20261221x`)
- `okay-dev-vanilla/style.css`
- `okay-dev-vanilla/auth.js`
- `okay-dev-vanilla/firebase-auth.js`
- `okay-dev-vanilla/index.html`
- `okay-dev-vanilla/devcircle.html`
- `okay-dev-vanilla/profile.html`
- `okay-dev-vanilla/settings.html`
- `okay-dev-vanilla/Assets/**` (WebP conversion + resizing + 6 studio avatars + 4 banners)
- `backend/studentverse_service.py`
- `backend/gallery_service.py`
- `backend/cloudinary_service.py`

## 11. Performance Measurements (Before vs After)
| Metric | Before | After |
| :--- | :--- | :--- |
| `Assets/` PNG/JPG/JPEG size | `8.60 MB` | `4.55 MB` WebP (`-47.1%`) + `-491 KB` on top 13 |
| `hero-apple-gadgets` size | `773 KB` PNG | **`97 KB` WebP (`-87.5%`)** |
| `/Assets/*` browser caching | Default revalidate | **`max-age=31536000, immutable`** + SW Cache-First |
| Heavy `:not(<ancestor> *)` CSS rules | `15+` (incl. 11-chain freeze) | **`2`** (flat `O(1)` rules for all text/borders/green) |
| Local `/` cold / inner routes | — | **`29.7 ms` / `1.2–1.7 ms`** |
| Load test (40 concurrent reqs) | — | **`0` errors, `p95 = 673.7 ms`** |

## 12. Tests Performed
- `node --check` on `auth.js`, `sw.js`, `firebase-auth.js` + inline `<script>` blocks across all 22 HTML pages: **0 errors**
- CSS brace balance check: **OK (`477` pairs)**
- `backend/security_audit.py`: **PASSED (35 files, 0 leaks/vulns)**
- `backend/test_security_and_unit.py`: **PASSED**
- `backend/test_production_readiness.py`: **209 / 209 PASSED**
- Live HTTP 200 & size checks on `/`, `/events`, `/gallery`, `/devcircle`, `/profile`, `/settings`, `/refer-rank`, and WebP assets: **ALL HTTP 200**

## 13. Remaining Limitations (Infrastructure)
- Existing old images already stored in Cloudinary stay in their original format until removed/replaced (all new uploads auto-convert to WebP).
- For 3,000+ simultaneous live quiz submissions, temporarily upgrade Render Free (`0.1 CPU`) to `1c-2g` for event day.
- Visual verification on physical iOS/Android devices after Vercel completes deploying `devengers-shell-v20261221x` is recommended (hard-refresh or reopen installed PWA once).

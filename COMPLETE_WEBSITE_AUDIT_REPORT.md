# COMPLETE WEBSITE AUDIT REPORT — Devengers

**Audit Date:** 2026-12-21  
**Project:** Devengers (`https://www.devengers.org`)  
**Stack:** Static Vanilla HTML/CSS/Tailwind/JS on **Vercel** + Python `ThreadingTCPServer` API on **Render Free** (`devengers-api`) + **Turso** (SQLite HTTP) + **Cloudinary** CDN + **Firebase Auth**

---

## 1. Architecture Overview & Inventory
- **Public HTML Pages:** 22 (`index.html`, `events.html`, `learn.html`, `campus.html`, `dsa.html`, `gallery.html`, `certificates.html`, `refer-rank.html`, `devcircle.html`, `about.html`, `details.html`, `jobs.html`, `contact.html`, `privacy.html`, `terms.html`, `login.html`, `register.html`, `forgot-password.html`, `profile.html`, `settings.html`, `404.html`, `500.html`)
- **Admin HTML Views:** 6 (`backend/admin_views/*.html`, protected server-side behind auth/RBAC and obscured route `/dvg-studio-k9x2-*`)
- **Frontend JS/CSS:** 6 JS files (`auth.js`, `app.js`, `script.js`, `theme.js`, `sw.js`, etc.) + 1 global stylesheet (`style.css`, 460 balanced CSS rule blocks)
- **Backend Python Modules:** 30 files (0 external runtime vulnerabilities)
- **Database:** 37 verified SQLite/Turso tables (`PRAGMA integrity_check = ok`)

---

## 2. Audit Coverage Totals
| Category | Total Inspected | Result |
| :--- | :---: | :--- |
| Public Routes (HTTP 200 check) | **20 / 20** | All return `HTTP 200` |
| Links (internal & external tags) | **850** | `0` broken internal links |
| Images (`<img>` tags across HTML) | **132** | `0` broken local asset paths |
| Buttons & Interactive Controls | **285** | No dead controls left |
| Forms | **10** | Validated & protected |
| Automated Audit Suite | **209 checks** | **209 / 209 PASSED** |

---

## 3. Issues Discovered & Fixed

| ID | Severity | Page / Route | File & Line | Description | Root Cause | Fix Implemented | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **AUD-01** | **High** | `/about` | `okay-dev-vanilla/about.html` (L293–368) | 8 floating hero showcase images pointed to old `.jpeg`/`.png` URL-encoded paths (`Assets/Images%20Homepage%202/...`, `Assets/images%20Homepage/...`) after WebP conversion. | Earlier string replacement matched decoded spaces (` `), missing `%20`-encoded URLs. | Updated all 8 paths to `.webp` and verified on disk. | **Fixed & Verified** |
| **AUD-02** | **High** | `/devcircle`, `/profile`, `/settings` | `devcircle.html`, `profile.html`, `settings.html` | Navbar lacked Theme Toggle & Notification Bell; previously shifted left due to conflicting Tailwind `left-1/2 -translate-x-1/2`. | Custom `<nav>` markup diverged from canonical global `.devengers-navbar-fixed` header. | Replaced with canonical centered navbar + Theme Toggle + Notification Bell + Auth pills. | **Fixed & Verified** |
| **AUD-03** | **High** | `/devcircle` | `devcircle.html` | Doubt Exchange replies had no **"Mark Accepted (+10)"** button despite backend endpoint existing. | Frontend never wired `/api/devcircle/posts/<id>/accept`. | Added Accept Answer button for question authors; awards `+10` reputation points. | **Fixed & Verified** |
| **AUD-04** | **High** | `/gallery` | `gallery.html` (L2006) | Clicking creators/commenters opened an inline popup instead of their LinkedIn-style public profile. | `openMemberMiniProfile()` did not route to `/profile?u=<id>`. | Routed directly to `/profile?u=<user_id>` when `userId` is present. | **Fixed & Verified** |
| **AUD-05** | **High** | `/settings` | `settings.html` (L279) | Uploading a profile **banner** sent `type` instead of `media_type` in `FormData`, causing backend to default to `avatar`. | Field name mismatch with `backend/serve.py` line 4081. | Changed to `fd.append('media_type', kind)` placed before `file`. | **Fixed & Verified** |
| **AUD-06** | **High** | `/settings` | `settings.html` | No visible **Delete Account** button in Settings after moving account controls there. | Backend `DELETE /api/user/account` existed without UI trigger. | Added two-click confirmation Delete Account control in Settings. | **Fixed & Verified** |
| **AUD-07** | **Medium** | `/jobs` | `jobs.html` (L271–456) | 7 dead `href="#"` links labeled `> APPLY NOW` and `> EMAIL`. | Placeholder anchor targets left in static template. | Wired `APPLY NOW` → `/events?cat=Jobs` and `EMAIL` → `/contact`. | **Fixed & Verified** |
| **AUD-08** | **Medium** | `/about` | `about.html` (L293–368) | 5 floating hero images missed `alt` attributes (accessibility & SEO). | Omitted during initial layout creation. | Added descriptive `alt` text to all 5 images. | **Fixed & Verified** |
| **AUD-09** | **Medium** | `/devcircle`, `/profile`, `/settings` | Multiple | Light Mode contrast bugs (dark avatar ring border on white card, pale yellow/emerald badges, `bg-white/5` buttons). | Missing `html[data-theme="peach"]` overrides. | Added explicit high-contrast Light Mode styles across all 3 pages. | **Fixed & Verified** |
| **AUD-10** | **Medium** | `/devcircle` | `devcircle.html` | No **"Load More"** pagination, no `res.ok` error feedback, generic composer placeholder. | Initial v1 fetch capped at `limit=20`. | Added `offset` pagination, `res.ok` error handling, and contextual placeholders. | **Fixed & Verified** |
| **AUD-11** | **Medium** | Global Mobile Sidebar | `auth.js` (L830) | Logged-out mobile sidebar showed a Settings gear icon that bounced straight to `/login`. | Settings icon rendered regardless of auth state. | Show Settings gear only when signed in; show clean `Sign In to Your Profile` button when logged out. | **Fixed & Verified** |
| **AUD-12** | **Medium** | `/devcircle`, `/profile`, `/settings` | Multiple | Missing `manifest.webmanifest`, `app.js`, and standard `<footer>`. | New pages omitted PWA manifest/footer boilerplate. | Added `manifest.webmanifest`, `app.js`, `theme-color`, `og:title`, and standard footers. | **Fixed & Verified** |
| **AUD-13** | **Low** | `/settings` | `settings.html` | Missing `<meta name="description">` and `<link rel="canonical">`. | Omitted on noindex settings page. | Added canonical & description meta tags. | **Fixed & Verified** |
| **AUD-14** | **Low** | `/devcircle`, `/profile` | `devcircle.html`, `profile.html` | Native blocking `alert()` / `prompt()` dialogs used for feedback. | Quick initial implementation. | Replaced with sleek non-blocking in-app pill toasts. | **Fixed & Verified** |
| **AUD-15** | **Low** | Global Assets | `okay-dev-vanilla/Assets/` | 86 PNG/JPG/JPEG assets totaled `8.60 MB`. | Uncompressed legacy formats. | Converted 86 assets to **WebP** (`4.55 MB` total, **`4.05 MB` / `47.1%` saved**). | **Fixed & Verified** |

---

## 4. Security Audit Summary
- **Dependency & Secret Scan (`backend/security_audit.py`):** **PASSED** (35 files, 0 leaks, 0 external runtime supply-chain deps).
- **Static Frontend Scan:** **0** hardcoded secrets, **0** leaked admin URLs, **0** `eval()` / `new Function()` / `document.write()` sinks.
- **Live API Leak Scan (15 public endpoints):** **0** leaks of `password_hash`, `salt`, tokens, tracebacks, or internal ranking weights (`_rank_score` / `viral_score`).
- **Auth / RBAC Bypass Test:** All protected write routes and `GET /api/user/settings` rejected unauthenticated calls with `HTTP 401`.
- **Sensitive Files (`/.env`, `/devengers.db`, `/serve.py`, `/auth.py`, `/../serve.py`, `/__pycache__`):** All blocked (`HTTP 403`).
- **Live Security Headers (`https://www.devengers.org/`):** `HTTP/2`, `Strict-Transport-Security` (preload), `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`.

---

## 5. Performance Summary
- **Static Assets:** Converted 86 images to WebP (**47.1% smaller**, `4.05 MB` saved).
- **Cloudinary Uploads:** Every upload path (avatars, banners, project thumbnails, posters, events, cert templates, auto-captured screenshots) converts to **WebP** and delivers via **`f_auto,q_auto:good,c_limit,w_1400`**.
- **Gallery Live Demo Screenshots:** Upgraded `_capture_webpage_screenshot()` priority (`thum.io` → `Microlink` → `WordPress mShots` → `og:image`) before falling back to GitHub.
- **DevCircle:** Parallel initial fetches + 45s in-memory tab cache + batched non-blocking impressions + server-side LinkedIn-style viral ranking.
- **Load Test:** 40 concurrent requests → `0` errors, **`p95 = 722.8 ms`** locally.

---

## 6. Automated Test Results
- `backend/security_audit.py`: **PASSED**
- `backend/test_security_and_unit.py`: **PASSED** (unit, crypto, CSRF, RBAC, SQLi, pagination, account deletion, load test)
- `backend/test_production_readiness.py`: **209 / 209 PASSED**
- Public Route Smoke Check: **20 / 20 HTTP 200**
- Local Broken Asset Check (incl. `%20` URL-encoded paths): **0 broken local assets**

---

## 7. Known Limitations & Infrastructure Recommendations
1. **3,000+ Concurrent Live Quiz Traffic:** Current backend runs on **Render Free (`0.1 CPU`, `512 MB RAM`, single Python process)**. Upgrade temporarily to **Render `1c-2g` ($25/mo, pro-rated ≈ under $1/day)** for live quiz bursts, and serve quiz questions as static JSON on Vercel CDN with random submit jitter + retries.
2. **Post-Quantum Hybrid ML-KEM (`X25519MLKEM768`):** TLS 1.3 key exchange is managed at the hosting edge (Vercel/Render/Cloudflare), not in application code. Enable **Cloudflare Free** (with `SSL = Full (Strict)` and cache bypass on `/api/*`, `/__/auth/*`, `/sw.js`) if you specifically need edge ML-KEM today.
3. **Slow RAM Trend on Render Free:** Metrics showed RAM creeping from ~26% to ~45% over 48h — healthy now, monitor if it approaches 80%.
4. **Old Cloudinary Media:** Existing assets already stored in Cloudinary stay in their original format until replaced/deleted; all new uploads are automatically compressed to WebP.
5. **Visual Browser / Lighthouse Audit:** Automated static, HTTP, API, security, and unit/load checks ran cleanly; consider running a manual Lighthouse pass on deployed `https://www.devengers.org` after Vercel finishes deploying.
